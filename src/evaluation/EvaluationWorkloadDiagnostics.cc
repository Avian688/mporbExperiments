// SPDX-License-Identifier: LGPL-3.0-or-later
#include "EvaluationWorkloadDiagnostics.h"

#include "../../../mporb/src/transportlayer/tcp/flavours/MpOrbSemiCoupledAlpha.h"
#include "../../../mporb/src/transportlayer/tcp/MpOrbUtilizationScheduler.h"
#include "../../../mptcp/src/transportlayer/tcp/SubflowConnection.h"
#include "../../../mptcp/src/transportlayer/tcp/MpTcpConnection.h"
#include "../../../tcpPaced/src/transportlayer/tcp/flavours/TcpPacedFamily.h"

#include "inet/common/ProtocolTag_m.h"
#include "inet/common/ModuleAccess.h"
#include "inet/common/Simsignals.h"
#include "inet/linklayer/ppp/Ppp.h"
#include "inet/linklayer/ppp/PppFrame_m.h"
#include "inet/networklayer/common/InterfaceTable.h"
#include "inet/networklayer/common/L3AddressTag_m.h"
#include "inet/networklayer/ipv4/Ipv4.h"
#include "inet/networklayer/ipv4/Ipv4Header_m.h"
#include "inet/queueing/contract/IPacketQueue.h"
#include "inet/transportlayer/tcp/Tcp.h"
#include "inet/transportlayer/tcp_common/TcpHeader.h"

#include <algorithm>
#include <array>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iterator>
#include <limits>
#include <map>
#include <optional>
#include <unordered_map>

namespace mporbexperiments {

using namespace omnetpp;
using namespace inet;
using namespace inet::tcp;
using namespace inet::queueing;

namespace {

const simsignal_t stateSignal = cComponent::registerSignal("mpTcpDiagnosticState");
const simsignal_t synTimerSignal = cComponent::registerSignal("mpTcpDiagnosticSynTimer");
const simsignal_t sentSignal = cComponent::registerSignal("mpTcpDiagnosticPayloadBytes");
const simsignal_t retransmitSignal = cComponent::registerSignal("mpTcpDiagnosticRetransmitBytes");
const simsignal_t schedulerSelectedSignal = cComponent::registerSignal("mpTcpSchedulerSelected");
const simsignal_t schedulerRedirectSignal = cComponent::registerSignal("mpOrbSchedulerRedirect");

struct Endpoint {
    int pair;
    bool sender;
};

struct Flow {
    int id;
    int pair;
    SimTime arrival;
    int basePort;
};

struct Identity {
    const Flow *flow;
    int rank;
    bool forward;
};

struct Segment {
    Ptr<const TcpHeader> tcp;
    Ipv4Address source;
    Ipv4Address destination;
};

struct TracedPacket {
    Identity identity;
    const char *phase;
    Ptr<const TcpHeader> header;
};

std::optional<Segment> segment(const Packet& packet)
{
    // An interrupted PPP transmission can have a partial header. Known
    // handshake packets use their cached endpoint header at later events.
    if (packet.hasBitError())
        return std::nullopt;
    const auto tag = packet.findTag<PacketProtocolTag>();
    const auto *protocol = tag ? tag->getProtocol() : nullptr;
    if (protocol == &Protocol::tcp) {
        const auto req = packet.findTag<L3AddressReq>();
        const auto ind = packet.findTag<L3AddressInd>();
        if (!req && !ind)
            return std::nullopt;
        return Segment{packet.peekAtFront<TcpHeader>(),
                       (req ? req->getSrcAddress() : ind->getSrcAddress()).toIpv4(),
                       (req ? req->getDestAddress() : ind->getDestAddress()).toIpv4()};
    }

    b offset(0);
    if (protocol == &Protocol::ppp) {
        const auto ppp = packet.peekAtFront<PppHeader>();
        protocol = ProtocolGroup::getPppProtocolGroup()->findProtocol(ppp->getProtocol());
        offset = ppp->getChunkLength();
    }
    if (protocol != &Protocol::ipv4)
        return std::nullopt;
    const auto ip = packet.peekDataAt<Ipv4Header>(offset);
    if (ip->getProtocol() != &Protocol::tcp)
        return std::nullopt;
    return Segment{packet.peekDataAt<TcpHeader>(offset + ip->getChunkLength()),
                   ip->getSrcAddress(), ip->getDestAddress()};
}

struct Handshake {
    std::optional<uint32_t> synEnd, synAckEnd;
    bool waitingForFinalAck = false;
};

struct RankBin {
    uint64_t sent = 0, retransmitted = 0, newPayload = 0;
    int fsm = TCP_S_INIT;
    bool active = false, stale = false, cwndLimited = false;
    uint32_t cwnd = 0, unsent = 0, queued = 0, metaBacklog = 0;
    double pacingMbps = 0;

    void read(SubflowConnection& subflow)
    {
        auto *meta = subflow.getMetaConnection();
        fsm = subflow.getFsmState();
        active = subflow.isTransportActiveForScheduler();
        stale = subflow.isSchedulerStale();
        auto *algorithm = dynamic_cast<TcpPacedFamily *>(subflow.getTcpAlgorithm());
        cwnd = algorithm ? algorithm->getCwnd() : 0;
        unsent = subflow.getSchedulerUnsentBytes();
        queued = subflow.getSchedulerQueuedBytes();
        metaBacklog = meta ? meta->getBytesAvailable() : 0;
        cwndLimited = subflow.isCwndLimited(cwnd);
        pacingMbps = 8e-6 * subflow.getSchedulerPacingRateBytesPerSecond();
    }
};

struct QueueBin {
    IPacketQueue *queue;
    int link;
    bool forward;
    int peakPackets = 0;
    int64_t peakBytes = 0;
    uint64_t drops = 0, dropBytes = 0, removed = 0, wireBytes = 0;

    void sample()
    {
        peakPackets = std::max(peakPackets, queue->getNumPackets());
        peakBytes = std::max<int64_t>(peakBytes, B(queue->getTotalLength()).get());
    }
};

// Track distinct MPTCP data bytes across every rank of a download. Coalesce
// contiguous ranges so ordinary traffic only needs one entry per download.
uint64_t addPayloadRange(std::map<uint64_t, uint64_t>& sent, uint64_t start, uint64_t end)
{
    uint64_t added = end - start;
    auto next = sent.upper_bound(start);
    auto previous = next == sent.begin() ? sent.end() : std::prev(next);
    if (previous != sent.end() && previous->second >= start) {
        if (previous->second >= end)
            return 0;
        added -= previous->second - start;
    }
    else
        previous = sent.end();
    while (next != sent.end() && next->first <= end) {
        added -= std::min(end, next->second) - next->first;
        end = std::max(end, next->second);
        next = sent.erase(next);
    }
    if (previous != sent.end())
        previous->second = end;
    else
        sent.emplace_hint(next, start, end);
    return added;
}

const IPacketQueue *packetQueue(cComponent *component)
{
    if (auto *queue = dynamic_cast<const IPacketQueue *>(component))
        return queue;
    if (dynamic_cast<const Ppp *>(component))
        return dynamic_cast<const IPacketQueue *>(component->getParentModule()->getSubmodule("queue"));
    return nullptr;
}

int64_t byteLimit(const IPacketQueue& queue)
{
    const auto limit = queue.getMaxTotalLength();
    return limit < b(0) ? -1 : B(limit).get();
}

std::string dropReason(cObject *details)
{
    const auto *drop = dynamic_cast<const PacketDropDetails *>(details);
    if (!drop)
        return "";
    auto *reasons = cEnum::find("inet::PacketDropReason");
    const char *label = reasons ? reasons->getStringFor(drop->getReason()) : nullptr;
    return label ? label : std::to_string(drop->getReason());
}

void openCsv(std::ofstream& file, const std::filesystem::path& path, const std::string& header)
{
    file.open(path);
    if (!file)
        throw cRuntimeError("Cannot open diagnostic file %s", path.string().c_str());
    file << std::setprecision(12) << header << '\n';
}

} // namespace

struct EvaluationWorkloadDiagnostics::Capture {
    cModule *network;
    bool omega;
    bool recordHandshake;
    bool recordAllPairs;
    bool active = false;
    SimTime captureStart, captureEnd, binStart;
    std::string expectedSchedulerMode, selectedSchedulerMode;
    uint64_t verifiedSchedulers = 0, redirects = 0, redirectedBytes = 0, bcRank1Redirects = 0;
    std::map<std::pair<int, int>, Flow> flowsByPort;
    std::unordered_map<int, int> pairsByFlow;
    std::unordered_map<uint32_t, Endpoint> endpoints;
    std::map<std::pair<int, int>, Handshake> handshakes;
    std::unordered_map<msgid_t, TracedPacket> tracedPackets;
    std::unordered_map<int, msgid_t> queueArrivals;
    std::map<std::pair<int, int>, RankBin> rankBins;
    std::unordered_map<int, std::map<uint64_t, uint64_t>> payloadHistory;
    std::unordered_map<int, QueueBin> queueBins;
    std::unordered_map<int, int> coreInterfaces;
    std::array<uint64_t, 3> delivered{};
    std::ofstream packets, windows, senders, queues, apps, scheduler;

    Capture(cModule *network, const std::string& directory, bool omega, bool recordHandshake, bool recordAllPairs,
            SimTime start, SimTime end, const std::string& expectedMode) :
        network(network), omega(omega), recordHandshake(recordHandshake), recordAllPairs(recordAllPairs),
        captureStart(start), captureEnd(end),
        binStart(start), expectedSchedulerMode(expectedMode)
    {
        const std::filesystem::path path(directory);
        std::filesystem::create_directories(path);
        if (recordHandshake)
            openCsv(packets, path / "handshake.csv", "time_s,event,flow_id,pair,arrival_s,rank,direction,phase,component,"
                "packet_tree_id,src_port,dst_port,syn,ack,fin,rst,seq,ack_no,queue_packets,queue_limit_packets,"
                "queue_bytes,queue_limit_bytes,drop_reason,old_state,new_state,retry");
        openCsv(senders, path / "sender_bins.csv", std::string("start_s,end_s,flow_id,pair,rank,link,state,active,stale,"
                "cwnd_limited,cwnd_bytes,rank_unsent_bytes,rank_queued_bytes,meta_available_bytes,pacing_mbps,sent_bytes,retransmitted_bytes") +
                (recordHandshake ? "" : ",new_payload_bytes"));
        openCsv(queues, path / "queue_bins.csv", std::string("start_s,end_s,link,direction,component,carrier_at_end,"
                "end_packets,peak_packets,limit_packets,end_bytes,peak_bytes,limit_bytes,drops,dropped_bytes,removed_packets") +
                (recordHandshake ? "" : ",wire_bytes"));
        openCsv(apps, path / "delivery_bins.csv", "start_s,end_s,pair,delivered_bytes");
        if (!expectedSchedulerMode.empty())
            openCsv(scheduler, path / "scheduler.csv",
                    "start_s,end_s,selected_mode,verified_schedulers,redirects,redirected_bytes,bc_rank1_redirects");
        if (omega)
            openCsv(windows, path / "window_updates.csv", "time_s,flow_id,pair,rank,link,bottleneck_id,bottleneck,"
                    "u,echoed_pint_hop_id,echoed_pint_u,fair_share_mbps,rtt_s,srtt_s,pint_ai_bytes,alpha_ai_bytes,alpha_removed_bytes,omega_candidate_bytes,"
                    "omega_added_bytes,delta_pending_bytes,delta_applied_bytes,delta_grants,delta_zero_grants,"
                    "delta_no_grant_echoes,delta_budget_clipped_grants,cwnd_before_bytes,cwnd_after_bytes,cwnd_change_bytes,cwnd_limited,pacing_mbps");
    }

    std::optional<Identity> connection(SubflowConnection& subflow) const
    {
        const auto *host = subflow.getParentModule()->getParentModule();
        const auto port = flowsByPort.find({host->getIndex(), subflow.getLocalPort()});
        if (port == flowsByPort.end())
            return std::nullopt;
        // The rank is stored in the map key's low-level port block. The first
        // port belonging to this download is the meta socket at offset zero.
        const int rank = subflow.getLocalPort() - port->second.basePort;
        return Identity{&port->second, rank, host->isName("client")};
    }

    int link(int pair, int rank) const
    {
        const auto *paths = check_and_cast<const cValueArray *>(network->par("paths").objectValue());
        const auto *pairPaths = check_and_cast<const cValueArray *>(paths->get(pair).objectValue());
        return rank > 0 && rank <= pairPaths->size() ? pairPaths->get(rank - 1).intValue() + 1 : 0;
    }

    void enable(SubflowConnection& subflow)
    {
        const auto identity = connection(subflow);
        if (omega && identity && identity->forward && identity->rank > 0 && tracePair(identity->flow->pair)) {
            if (auto *algorithm = dynamic_cast<MpOrbSemiCoupledAlpha *>(subflow.getTcpAlgorithm()))
                algorithm->enableWindowUpdateTrace();
        }
    }

    bool tracePair(int pair) const { return recordHandshake || recordAllPairs || pair > 0; }

    void observePayload(cComponent *source, const Packet& packet)
    {
        const auto *ip = dynamic_cast<const Ipv4 *>(source);
        if (!ip)
            return;
        const auto protocol = packet.findTag<PacketProtocolTag>();
        if (!protocol || protocol->getProtocol() != &Protocol::tcp)
            return;
        const auto tcp = packet.peekAtFront<TcpHeader>();
        const int64_t size = packet.getByteLength() - tcp->getHeaderLength().get();
        if (size <= 0)
            return;
        const auto mapping = tcp->findTag<DataSequenceNumberTag>();
        if (!mapping)
            return;
        const auto port = flowsByPort.find({getContainingNode(ip)->getIndex(), tcp->getSrcPort()});
        if (port == flowsByPort.end() || tcp->getSrcPort() <= port->second.basePort)
            return;
        auto& history = payloadHistory[port->second.id];
        constexpr uint64_t sequenceSpace = uint64_t{1} << 32;
        const uint64_t start = mapping->getDataSequenceNumber();
        const uint64_t end = start + size;
        uint64_t newBytes = addPayloadRange(history, start, std::min(end, sequenceSpace));
        if (end > sequenceSpace)
            newBytes += addPayloadRange(history, 0, end - sequenceSpace);
        if (active)
            rankBins[{port->second.id, tcp->getSrcPort() - port->second.basePort}].newPayload += newBytes;
    }

    void start()
    {
        active = true;
        for (bool forward : {true, false}) {
            if (recordHandshake) {
                for (int i = 0; i < 3; ++i) {
                    auto *host = network->getSubmodule(forward ? "client" : "server", i);
                    const auto *table = check_and_cast<const InterfaceTable *>(host->getSubmodule("interfaceTable"));
                    for (int entry = 0; entry < table->getNumInterfaces(); ++entry) {
                        const auto *iface = table->getInterface(entry);
                        if (!iface->isLoopback() && !iface->getIpv4Address().isUnspecified())
                            endpoints.emplace(iface->getIpv4Address().getInt(), Endpoint{i, forward});
                    }
                }
            }
            const int links = network->par("bottlenecks");
            for (int i = 0; i < links; ++i) {
                auto *router = network->getSubmodule(forward ? "left" : "right", i);
                auto *interface = router->getSubmodule("ppp", 0);
                auto *queue = interface->getSubmodule("queue");
                queueBins.emplace(queue->getId(), QueueBin{check_and_cast<IPacketQueue *>(queue), i + 1, forward});
                queueBins.at(queue->getId()).sample();
                coreInterfaces.emplace(interface->getId(), queue->getId());
            }
        }
        sampleSenders(true);
    }

    void sampleSenders(bool enableTracing)
    {
        for (int i = 0; i < 3; ++i) {
            if (!tracePair(i))
                continue;
            auto *tcp = network->getSubmodule("client", i)->getSubmodule("tcp");
            for (cModule::SubmoduleIterator it(tcp); !it.end(); ++it) {
                auto *subflow = dynamic_cast<SubflowConnection *>(*it);
                if (!subflow || subflow->getState() == nullptr)
                    continue;
                const auto identity = connection(*subflow);
                if (!identity || identity->rank == 0)
                    continue;
                if (enableTracing)
                    enable(*subflow);
                rankBins[{identity->flow->id, identity->rank}].read(*subflow);
            }
        }
    }

    void flush(SimTime end)
    {
        sampleSenders(false);
        for (const auto& [key, bin] : rankBins) {
            const auto [flow, rank] = key;
            const int pair = pairsByFlow.at(flow);
            senders << binStart << ',' << end << ',' << flow << ',' << pair << ',' << rank << ',' << link(pair, rank)
                    << ',' << TcpConnection::stateName(bin.fsm) << ',' << bin.active << ',' << bin.stale
                    << ',' << bin.cwndLimited << ',' << bin.cwnd << ',' << bin.unsent << ',' << bin.queued
                    << ',' << bin.metaBacklog << ',' << bin.pacingMbps << ',' << bin.sent << ',' << bin.retransmitted;
            if (!recordHandshake)
                senders << ',' << bin.newPayload;
            senders << '\n';
        }
        for (auto& [id, bin] : queueBins) {
            const auto *module = network->getSimulation()->getModule(id);
            const auto *carrier = dynamic_cast<const NetworkInterface *>(module->getParentModule());
            bin.sample();
            queues << binStart << ',' << end << ',' << bin.link << ',' << (bin.forward ? "forward" : "reverse")
                   << ',' << module->getFullPath() << ',' << (carrier ? carrier->hasCarrier() : false)
                   << ',' << bin.queue->getNumPackets() << ',' << bin.peakPackets << ',' << bin.queue->getMaxNumPackets()
                   << ',' << B(bin.queue->getTotalLength()).get() << ',' << bin.peakBytes << ',' << byteLimit(*bin.queue)
                   << ',' << bin.drops << ',' << bin.dropBytes << ',' << bin.removed;
            if (!recordHandshake)
                queues << ',' << bin.wireBytes;
            queues << '\n';
            bin = QueueBin{bin.queue, bin.link, bin.forward};
            bin.sample();
        }
        for (int pair = 0; pair < 3; ++pair)
            apps << binStart << ',' << end << ',' << pair << ',' << delivered[pair] << '\n';
        delivered.fill(0);
        rankBins.clear();
        if (scheduler.is_open()) {
            scheduler << binStart << ',' << end << ',' << selectedSchedulerMode << ',' << verifiedSchedulers
                      << ',' << redirects << ',' << redirectedBytes << ',' << bcRank1Redirects << '\n';
            redirects = redirectedBytes = bcRank1Redirects = 0;
        }
        binStart = end;
    }

    bool handshakeFlow(const Flow& flow) const
    {
        return recordHandshake && flow.arrival >= SimTime(250, SIMTIME_S) && flow.arrival < SimTime(270, SIMTIME_S);
    }

    void handshakePrefix(const Identity& identity, const char *event, const char *phase, cComponent *component)
    {
        const auto& flow = *identity.flow;
        packets << simTime() << ',' << event << ',' << flow.id << ',' << flow.pair << ',' << flow.arrival
                << ',' << identity.rank << ',' << (identity.forward ? "forward" : "reverse")
                << ',' << phase << ',' << component->getFullPath();
    }

    std::optional<TracedPacket> identifyHandshake(const Packet& packet, bool sent)
    {
        const auto data = segment(packet);
        if (!data)
            return std::nullopt;
        const auto from = endpoints.find(data->source.getInt()), to = endpoints.find(data->destination.getInt());
        if (from == endpoints.end() || to == endpoints.end() || from->second.sender == to->second.sender ||
                from->second.pair != to->second.pair)
            return std::nullopt;
        const auto& tcp = *data->tcp;
        const bool forward = from->second.sender;
        const int pair = from->second.pair;
        const int port = forward ? tcp.getSrcPort() : tcp.getDestPort();
        const auto lookup = flowsByPort.find({pair, port});
        if (lookup == flowsByPort.end() || !handshakeFlow(lookup->second))
            return std::nullopt;
        const int rank = port - lookup->second.basePort;
        const auto identity = Identity{&lookup->second, rank, forward};
        auto& handshake = handshakes[{identity.flow->id, rank}];
        const char *phase = nullptr;
        if (tcp.getSynBit()) {
            phase = tcp.getAckBit() ? "SYN-ACK" : "SYN";
            if (sent && forward && !tcp.getAckBit())
                handshake.synEnd = tcp.getSequenceNo() + 1;
            if (sent && !forward && tcp.getAckBit()) {
                handshake.synAckEnd = tcp.getSequenceNo() + 1;
                handshake.waitingForFinalAck = true;
            }
        }
        else if (tcp.getRstBit())
            phase = "RST";
        else if (tcp.getAckBit() && forward && sent && handshake.waitingForFinalAck &&
                tcp.getSequenceNo() == handshake.synEnd && tcp.getAckNo() == handshake.synAckEnd) {
            phase = "ACK";
            handshake.waitingForFinalAck = false;
        }
        return phase ? std::optional<TracedPacket>{TracedPacket{identity, phase, data->tcp}} : std::nullopt;
    }

    void tracePacket(cComponent *source, simsignal_t signal, const Packet& packet, cObject *details)
    {
        const bool ip = dynamic_cast<Ipv4 *>(source) != nullptr;
        const bool ppp = dynamic_cast<Ppp *>(source) != nullptr;
        const auto *queue = packetQueue(source);
        const bool sent = signal == packetReceivedFromUpperSignal && ip;
        const char *event = nullptr;
        if (signal == packetDroppedSignal) event = "dropped";
        else if (signal == packetRemovedSignal && queue) event = "removed";
        else if (signal == packetPushStartedSignal && queue) event = "queue_arrival";
        else if (signal == packetPulledSignal && queue) event = "dequeued";
        else if (sent) event = "sent";
        else if (signal == packetSentToUpperSignal && ip) event = "received";
        else if (signal == packetSentToLowerSignal && ppp) event = "link_sent";
        else if (signal == packetSentToUpperSignal && ppp) event = "link_received";
        if (!event)
            return;
        const auto tree = packet.getTreeId();
        auto found = tracedPackets.find(tree);
        if (found == tracedPackets.end()) {
            auto candidate = identifyHandshake(packet, sent);
            if (!candidate)
                return;
            found = tracedPackets.emplace(tree, std::move(*candidate)).first;
        }
        if (signal == packetPushStartedSignal)
            queueArrivals[source->getId()] = tree;
        writeHandshake(source, event, found->second, tree, queue, details);
    }

    void traceQueueAdmission(cComponent *source)
    {
        const auto arrival = queueArrivals.find(source->getId());
        if (arrival == queueArrivals.end())
            return;
        const auto tree = arrival->second;
        queueArrivals.erase(arrival);
        const auto *queue = packetQueue(source);
        for (int i = queue->getNumPackets() - 1; i >= 0; --i) {
            if (queue->getPacket(i)->getTreeId() == tree) {
                writeHandshake(source, "queued", tracedPackets.at(tree), tree, queue, nullptr);
                break;
            }
        }
    }

    void writeHandshake(cComponent *source, const char *event, const TracedPacket& traced,
                        msgid_t tree, const IPacketQueue *queue, cObject *details)
    {
        const auto& [identity, phase, header] = traced;
        const auto& tcp = *header;
        handshakePrefix(identity, event, phase, source);
        packets << ',' << tree << ',' << tcp.getSrcPort() << ',' << tcp.getDestPort()
                << ',' << tcp.getSynBit() << ',' << tcp.getAckBit() << ',' << tcp.getFinBit() << ',' << tcp.getRstBit()
                << ',' << tcp.getSequenceNo() << ',' << tcp.getAckNo();
        if (queue)
            packets << ',' << queue->getNumPackets() << ',' << queue->getMaxNumPackets()
                    << ',' << B(queue->getTotalLength()).get() << ',' << byteLimit(*queue);
        else
            packets << ",,,,";
        packets << ',' << dropReason(details) << ",,,\n";
    }

    void traceWindow(SubflowConnection& subflow, const MpOrbWindowUpdate& update)
    {
        const auto identity = connection(subflow);
        if (!identity || !identity->forward || identity->rank == 0 || !tracePair(identity->flow->pair))
            return;
        const auto& flow = *identity->flow;
        const auto *hop = update.pintHopId >= 0 ? network->getSimulation()->getModule(update.pintHopId) : nullptr;
        windows << simTime() << ',' << flow.id << ',' << flow.pair << ',' << identity->rank
                << ',' << link(flow.pair, identity->rank) << ',' << update.pintHopId
                << ',' << (hop ? hop->getFullPath() : "") << ',' << update.u
                << ',' << update.echoedPintHopId << ',' << update.echoedPintU << ',' << 8e-6 * update.fairShareBytesPerSecond
                << ',' << update.rttSeconds << ',' << update.smoothedRttSeconds
                << ',' << update.pintIncrease << ',' << update.alphaIncrease << ',' << update.alphaRemoved
                << ',' << update.omegaProposed << ',' << update.omegaRestored << ',' << update.deltaPendingWholeBytes
                << ',' << (static_cast<int64_t>(update.cwndAfter) - update.windowBeforeShuffle)
                << ',' << update.deltaGrants << ',' << update.deltaZeroGrants << ',' << update.deltaNoGrant
                << ',' << update.deltaBudgetClipped << ',' << update.cwndBefore << ',' << update.cwndAfter
                << ',' << (static_cast<int64_t>(update.cwndAfter) - update.cwndBefore)
                << ',' << update.cwndLimited << ',' << update.pacingRateMbps << '\n';
    }
};

Define_Module(EvaluationWorkloadDiagnostics);

EvaluationWorkloadDiagnostics::EvaluationWorkloadDiagnostics() = default;

EvaluationWorkloadDiagnostics::~EvaluationWorkloadDiagnostics()
{
    unsubscribeAll();
    cancelAndDelete(tick);
}

void EvaluationWorkloadDiagnostics::initialize()
{
    const SimTime start(par("captureStart").doubleValue()), end(par("captureEnd").doubleValue());
    if (start < SIMTIME_ZERO || end <= start)
        throw cRuntimeError("Invalid workload diagnostic time window");
    auto *network = getParentModule();
    capture = std::make_unique<Capture>(network, par("outputDirectory").stdstringValue(), par("omega").boolValue(),
            par("recordHandshake").boolValue(), par("recordAllPairs").boolValue(), start, end,
            par("expectedSchedulerMode").stdstringValue());
    if (!capture->expectedSchedulerMode.empty())
        network->subscribe(schedulerSelectedSignal, this);
    // Remember the traced senders' original DSNs before capture so later reinjections do
    // not inflate the first-transmission counts in the short replay.
    if (!capture->recordHandshake)
        for (int pair : {0, 1, 2})
            if (capture->tracePair(pair))
                network->getSubmodule("client", pair)->subscribe(packetReceivedFromUpperSignal, this);
    tick = new cMessage("diagnostic-bin");
    tick->setSchedulingPriority(std::numeric_limits<short>::min());
    scheduleAt(start, tick);
}

void EvaluationWorkloadDiagnostics::registerFlow(int id, int pair, SimTime arrival, int basePort, int stride)
{
    // Applications register their schedules during INITSTAGE_LAST.
    capture->pairsByFlow.emplace(id, pair);
    for (int rank = 0; rank < stride; ++rank)
        capture->flowsByPort.emplace(std::make_pair(pair, basePort + rank), Flow{id, pair, arrival, basePort});
}

void EvaluationWorkloadDiagnostics::receiveBytes(int id, int64_t bytes)
{
    if (capture->active)
        capture->delivered.at(capture->pairsByFlow.at(id)) += bytes;
}

void EvaluationWorkloadDiagnostics::handleMessage(cMessage *)
{
    const auto now = simTime();
    if (now == capture->captureStart) {
        if (capture->scheduler.is_open()) {
            if (capture->verifiedSchedulers == 0)
                throw cRuntimeError("No MPTCP scheduler selection was observed before capture. Rebuild the diagnostic libraries.");
            getParentModule()->subscribe(schedulerRedirectSignal, this);
        }
        for (auto signal : {stateSignal, sentSignal, retransmitSignal, Tcp::tcpConnectionAddedSignal,
                            MpOrbSemiCoupledAlpha::windowUpdateSignal, packetPushStartedSignal, packetPushEndedSignal,
                            packetPulledSignal, packetRemovedSignal, packetDroppedSignal, packetSentToLowerSignal})
            getParentModule()->subscribe(signal, this);
        if (capture->recordHandshake)
            for (auto signal : {synTimerSignal, packetReceivedFromUpperSignal, packetSentToUpperSignal})
                getParentModule()->subscribe(signal, this);
        capture->start();
    }
    else
        capture->flush(now);
    if (now == capture->captureEnd) {
        capture->active = false;
        unsubscribeAll();
    }
    else
        scheduleAt(std::min(now + SimTime(100, SIMTIME_MS), capture->captureEnd), tick);
}

void EvaluationWorkloadDiagnostics::receiveSignal(cComponent *source, simsignal_t signal, intval_t value, cObject *)
{
    auto *subflow = dynamic_cast<SubflowConnection *>(source);
    if (!subflow)
        return;
    const auto identity = capture->connection(*subflow);
    if (signal == schedulerRedirectSignal) {
        ++capture->redirects;
        capture->redirectedBytes += value;
        if (identity && identity->forward && identity->flow->pair > 0 && identity->rank == 1)
            ++capture->bcRank1Redirects;
        return;
    }
    if (!identity || identity->rank == 0)
        return;
    if (signal == stateSignal)
        capture->enable(*subflow);
    if (identity->forward && capture->tracePair(identity->flow->pair)) {
        auto& bin = capture->rankBins[{identity->flow->id, identity->rank}];
        if (signal == stateSignal)
            bin.read(*subflow);
        if (signal == sentSignal) bin.sent += value;
        if (signal == retransmitSignal) bin.retransmitted += value;
    }
    if (!capture->handshakeFlow(*identity->flow))
        return;
    if (signal == stateSignal || signal == synTimerSignal) {
        capture->handshakePrefix(*identity, signal == stateSignal ? "state" : "syn_timer", "", source);
        capture->packets << ",," << subflow->getLocalPort() << ',' << subflow->getRemotePort() << std::string(12, ',');
        if (signal == stateSignal)
            capture->packets << TcpConnection::stateName(value) << ',' << TcpConnection::stateName(subflow->getFsmState()) << ',';
        else
            capture->packets << ',' << TcpConnection::stateName(subflow->getFsmState()) << ',' << value;
        capture->packets << '\n';
    }
}

void EvaluationWorkloadDiagnostics::receiveSignal(cComponent *source, simsignal_t signal, const char *mode, cObject *)
{
    if (signal != schedulerSelectedSignal)
        return;
    auto& scheduler = check_and_cast<MpTcpConnection *>(source)->getPacketScheduler();
    if (capture->expectedSchedulerMode != mode || !scheduler.usesCwndBoundedScheduling() ||
            dynamic_cast<const MpOrbUtilizationScheduler *>(&scheduler) == nullptr)
        throw cRuntimeError("Expected cwnd-bounded %s, but %s selected %s. Rebuild mptcp, mporb and mporbExperiments.",
                capture->expectedSchedulerMode.c_str(), source->getFullPath().c_str(), mode);
    capture->selectedSchedulerMode = mode;
    if (capture->verifiedSchedulers++ == 0)
        EV_INFO << "Verified active replay scheduler " << mode << " (cwnd-bounded)\n";
}

void EvaluationWorkloadDiagnostics::receiveSignal(cComponent *source, simsignal_t signal, cObject *value, cObject *details)
{
    if (!capture->recordHandshake && signal == packetReceivedFromUpperSignal) {
        if (const auto *packet = dynamic_cast<const Packet *>(value))
            capture->observePayload(source, *packet);
        return;
    }
    if (signal == MpOrbSemiCoupledAlpha::windowUpdateSignal) {
        capture->traceWindow(*check_and_cast<SubflowConnection *>(source), *check_and_cast<MpOrbWindowUpdate *>(value));
        return;
    }
    if (signal == Tcp::tcpConnectionAddedSignal) {
        if (auto *subflow = dynamic_cast<SubflowConnection *>(value))
            capture->enable(*subflow);
        return;
    }

    auto bin = capture->queueBins.find(source->getId());
    if (bin == capture->queueBins.end() && dynamic_cast<Ppp *>(source)) {
        const auto core = capture->coreInterfaces.find(source->getParentModule()->getId());
        if (core != capture->coreInterfaces.end())
            bin = capture->queueBins.find(core->second);
    }
    const auto *packet = dynamic_cast<const Packet *>(value);
    if (bin != capture->queueBins.end()) {
        bin->second.sample();
        if (signal == packetDroppedSignal && packet) {
            ++bin->second.drops;
            bin->second.dropBytes += packet->getByteLength();
        }
        else if (signal == packetRemovedSignal)
            ++bin->second.removed;
        else if (signal == packetSentToLowerSignal && packet)
            bin->second.wireBytes += packet->getByteLength();
    }
    if (packet && simTime() >= SimTime(250, SIMTIME_S))
        capture->tracePacket(source, signal, *packet, details);
    if (signal == packetPushEndedSignal && simTime() >= SimTime(250, SIMTIME_S))
        capture->traceQueueAdmission(source);
}

void EvaluationWorkloadDiagnostics::finish()
{
    unsubscribeAll();
    for (auto *file : {&capture->packets, &capture->senders, &capture->queues, &capture->apps, &capture->windows,
                       &capture->scheduler}) {
        if (file->is_open()) {
            file->close();
            if (!*file)
                throw cRuntimeError("Failed to write workload diagnostic CSV");
        }
    }
}

} // namespace mporbexperiments

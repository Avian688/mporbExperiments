// SPDX-License-Identifier: LGPL-3.0-or-later
#include "../workload/WorkloadObserver.h"
#include "../workload/WorkloadEndpoint.h"
#include "../../../mptcp/src/transportlayer/tcp/MpTcp.h"
#include "inet/transportlayer/tcp/flavours/TcpBaseAlgState_m.h"
#include <iostream>
#include <sstream>
#include "EvaluationWorkloadDiagnostics.h"

#include <algorithm>
#include <fstream>
#include <iomanip>
#include <limits>
#include <unordered_map>
#include <utility>
#include <vector>

#include "inet/common/InitStages.h"
#include "inet/common/Simsignals.h"
#include "inet/common/packet/Packet.h"
#include "../../../mptcp/src/transportlayer/tcp/SubflowConnection.h"

namespace mporbexperiments {

using namespace omnetpp;

class EvaluationWorkloadMetrics : public cSimpleModule, public cListener, public WorkloadObserver
{
    struct Socket {
        WorkloadEndpoint *app = nullptr;
        int id = -1;

        inet::tcp::MpTcpConnection *meta() const
        {
            auto *tcp = app ? dynamic_cast<inet::tcp::MpTcp *>(app->getParentModule()->getSubmodule("tcp")) : nullptr;
            return tcp ? tcp->getMetaConnection(id) : nullptr;
        }
    };

    struct Flow {
        int pair;
        int64_t offered;
        simtime_t arrival;
        int64_t delivered = 0;
        simtime_t established = -1;
        simtime_t completion = -1;
        simtime_t failure = -1;
        Socket sender, receiver;
        simtime_t lastProgress = -1;
        bool done() const { return completion >= SIMTIME_ZERO || failure >= SIMTIME_ZERO; }
        std::vector<std::pair<size_t, uint64_t>> deliveredBySecond;
    };

    using Bins = std::vector<uint64_t>;
    std::unordered_map<int, Flow> flows;
    std::vector<Bins> pairBytes, linkBytes;
    std::vector<std::vector<Bins>> rankBytes;
    simtime_t duration;
    simtime_t arrivalCutoff;
    size_t seconds = 0;
    size_t outstanding = 0;
    cMessage *drainTimer = nullptr;
    bool arrivalsClosed = false;
    simtime_t idleTimeout, lastProgress;
    std::unordered_map<int, std::pair<uint32_t, uint32_t>> positions;
    int portBase = 0, portStride = 0;
    simsignal_t payloadSignal;
    EvaluationWorkloadDiagnostics *diagnostics = nullptr;

    int numInitStages() const override { return inet::NUM_INIT_STAGES; }

    void initialize(int stage) override
    {
        if (stage == inet::INITSTAGE_LAST) {
            auto *network = getParentModule();
            for (size_t pair = 0; pair < pairBytes.size(); ++pair)
                network->getSubmodule("server", pair)->getSubmodule("tcp")->subscribe(payloadSignal, this);
            for (size_t link = 0; link < linkBytes.size(); ++link)
                network->getSubmodule("left", link)->getSubmodule("ppp", 0)->getSubmodule("ppp")
                        ->subscribe(inet::packetSentToLowerSignal, this);
        }
        if (stage != inet::INITSTAGE_LOCAL)
            return;
        arrivalCutoff = par("arrivalCutoff");
        duration = arrivalCutoff >= SIMTIME_ZERO ? arrivalCutoff :
                SimTime::parse(getEnvir()->getConfig()->getConfigValue("sim-time-limit"));
        seconds = binCount(duration);
        if (arrivalCutoff >= SIMTIME_ZERO) {
            idleTimeout = par("drainIdleTimeout");
            if (idleTimeout <= SIMTIME_ZERO)
                throw cRuntimeError("drainIdleTimeout must be positive");
            drainTimer = new cMessage("workload-drain");
            scheduleAt(arrivalCutoff, drainTimer);
        }
        portBase = par("portBase");
        portStride = par("portStride");
        auto *network = getParentModule();
        diagnostics = dynamic_cast<EvaluationWorkloadDiagnostics *>(network->getSubmodule("diagnosticRecorder"));
        const int pairs = network->par("numConnections");
        const int links = network->par("bottlenecks");
        const auto *paths = check_and_cast<const cValueArray *>(network->par("paths").objectValue());
        pairBytes.assign(pairs, Bins(seconds));
        linkBytes.assign(links, Bins(seconds));
        rankBytes.resize(pairs);
        payloadSignal = registerSignal("tcpRcvPayloadBytes");
        for (int pair = 0; pair < pairs; ++pair) {
            const auto *ranks = check_and_cast<const cValueArray *>(paths->get(pair).objectValue());
            rankBytes[pair].assign(ranks->size(), Bins(seconds));
        }
    }

    static size_t binCount(simtime_t end)
    {
        const auto wholeSeconds = end.inUnit(SIMTIME_S);
        return wholeSeconds + (end > SimTime(wholeSeconds, SIMTIME_S));
    }

    void resizeBins(size_t count)
    {
        for (auto& bins : pairBytes)
            bins.resize(count);
        for (auto& bins : linkBytes)
            bins.resize(count);
        for (auto& pair : rankBytes)
            for (auto& bins : pair)
                bins.resize(count);
        seconds = count;
    }

    bool recordBin(size_t bin)
    {
        if (bin >= seconds && drainTimer)
            resizeBins(bin + 1);
        return bin < seconds;
    }

    void progress(Flow& flow)
    {
        lastProgress = flow.lastProgress = simTime();
    }

    void terminal(Flow& flow, bool failed)
    {
        if (flow.done())
            return;
        (failed ? flow.failure : flow.completion) = simTime();
        progress(flow);
        if (outstanding == 0)
            throw cRuntimeError("Workload outstanding count underflow");
        --outstanding;
        if (arrivalsClosed && outstanding == 0) {
            Enter_Method_Silent();
            // Include the last byte in a positive-width final bin.
            rescheduleAt(simTime() + SimTime::fromRaw(1), drainTimer);
        }
    }

    using Timers = std::unordered_multimap<int, const cMessage *>;

    void inspectConnection(Flow& flow, inet::tcp::TcpConnection *conn, const Timers *timers, std::ostream *out)
    {
        const auto *state = conn->getState();
        if (!state)
            return;
        // Sample cumulative ACK and receive frontiers. Retries, duplicate
        // segments, pacing and accounting ticks must never buy more time.
        const auto position = std::make_pair(state->snd_una, state->rcv_nxt);
        auto [it, inserted] = positions.emplace(conn->getId(), position);
        if (!inserted && it->second != position) {
            it->second = position;
            progress(flow);
        }
        if (!out)
            return;
        *out << "    " << conn->getFullPath() << " state=" << conn->stateName(conn->getFsmState())
             << " localPort=" << conn->getLocalPort() << " snd_una=" << state->snd_una
             << " snd_max=" << state->snd_max << " rcv_nxt=" << state->rcv_nxt
             << " syn_rexmit_count=" << state->syn_rexmit_count;
        if (auto *base = dynamic_cast<const inet::tcp::TcpBaseAlgStateVariables *>(state))
            *out << " rexmit_count=" << base->rexmit_count << " rto=" << base->rexmit_timeout;
        *out << " timers=[";
        auto range = timers->equal_range(conn->getId());
        for (auto t = range.first; t != range.second; ++t)
            *out << t->second->getName() << '@' << t->second->getArrivalTime() << ' ';
        *out << "]\n";
    }

    void inspectOutstanding(std::ostream *out = nullptr)
    {
        Timers timers;
        if (out) {
            auto *fes = getSimulation()->getFES();
            for (int i = 0; i < fes->getLength(); ++i) {
                auto *msg = dynamic_cast<cMessage *>(fes->get(i));
                if (msg && msg->isSelfMessage())
                    timers.emplace(msg->getArrivalModuleId(), msg);
            }
        }
        for (auto& [id, flow] : flows) {
            if (flow.done())
                continue;
            if (out)
                *out << "flow=" << id << " pair=" << flow.pair << " offered=" << flow.offered
                     << " delivered=" << flow.delivered << " arrival=" << flow.arrival
                     << " established=" << flow.established << " lastProgress=" << flow.lastProgress << '\n';
            for (auto *side : {&flow.sender, &flow.receiver}) {
                if (out)
                    *out << "  " << (side == &flow.sender ? "sender" : "receiver") << " socket=" << side->id
                         << " state=" << (side->app ? side->app->socketState(side->id) : "unopened") << '\n';
                auto *meta = side->meta();
                if (!meta) {
                    if (out)
                        *out << "    no live meta connection\n";
                    continue;
                }
                inspectConnection(flow, meta, &timers, out);
                for (auto *sub : meta->getSubflows())
                    inspectConnection(flow, sub, &timers, out);
            }
        }
    }

    void handleMessage(cMessage *msg) override
    {
        if (msg != drainTimer)
            throw cRuntimeError("Unexpected workload timer");
        if (!arrivalsClosed) {
            arrivalsClosed = true;
            lastProgress = simTime();
        }
        if (!outstanding)
            endSimulation();
        inspectOutstanding();
        if (simTime() - lastProgress >= idleTimeout) {
            const std::string path = par("flowFile").stdstringValue() + ".drain.txt";
            std::ofstream file(path);
            std::ostringstream dump;
            dump << "time=" << simTime() << " lastProgress=" << lastProgress << " outstanding=" << outstanding << '\n';
            inspectOutstanding(&dump);
            file << dump.str();
            file.close();
            if (!file)
                std::cerr << dump.str() << std::flush;
            throw cRuntimeError("Workload drain stalled for %s s with %zu outstanding downloads. Diagnostics in %s",
                                idleTimeout.str().c_str(), outstanding, file ? path.c_str() : "stderr");
        }
        scheduleAt(std::min(lastProgress + idleTimeout, simTime() + SimTime(30, SIMTIME_S)), drainTimer);
    }

    void socketOpened(int id, WorkloadEndpoint *app, int socketId, bool sending) override
    {
        auto& flow = flows.at(id);
        (sending ? flow.sender : flow.receiver) = {app, socketId};
        progress(flow);
    }

    void registerFlow(int id, int64_t bytes, simtime_t arrival, int sender, int receiver, int port, int stride) override
    {
        if (drainTimer && arrival >= arrivalCutoff)
            throw cRuntimeError("Workload transfer %d arrives at or after the arrival cutoff", id);
        if (sender != receiver || receiver < 0 || receiver >= static_cast<int>(pairBytes.size()) ||
                !flows.emplace(id, Flow{receiver, bytes, arrival}).second)
            throw cRuntimeError("Invalid or repeated evaluation workload transfer %d", id);
        ++outstanding;
        if (diagnostics)
            diagnostics->registerFlow(id, receiver, arrival, port, stride);
    }

    void connectionEstablished(int id) override
    {
        auto& flow = flows.at(id);
        if (!flow.done() && flow.established < SIMTIME_ZERO) {
            flow.established = simTime();
            progress(flow);
        }
    }

    void receiveBytes(int id, int64_t bytes) override
    {
        auto& flow = flows.at(id);
        if (flow.done() || bytes <= 0 || bytes > flow.offered - flow.delivered)
            throw cRuntimeError("Invalid or post-terminal delivery on flow %d", id);
        flow.delivered += bytes;
        progress(flow);
        if (flow.delivered == flow.offered)
            terminal(flow, false);
        const auto bin = simTime().inUnit(SIMTIME_S);
        if (recordBin(bin)) {
            pairBytes[flow.pair][bin] += bytes;
            auto& delivered = flow.deliveredBySecond;
            if (delivered.empty() || delivered.back().first != bin)
                delivered.emplace_back(bin, 0);
            delivered.back().second += bytes;
        }
        if (diagnostics)
            diagnostics->receiveBytes(id, bytes);
    }

    void socketFailed(int id) override
    {
        auto& flow = flows.at(id);
        if (flow.done())
            return;
        terminal(flow, true);
        // Each flow has a dedicated listenOnce socket. If all SYNs were
        // lost the listener never armed a timer and cannot infer failure.
        for (auto *side : {&flow.sender, &flow.receiver}) {
            auto *meta = side->meta();
            if (meta && meta->getFsmState() != inet::tcp::TCP_S_CLOSED)
                side->app->cancelSession(side->id);
        }
    }

    using cListener::receiveSignal;

    void receiveSignal(cComponent *source, simsignal_t signal, cObject *value, cObject *) override
    {
        const auto bin = simTime().inUnit(SIMTIME_S);
        if (signal == inet::packetSentToLowerSignal && recordBin(bin)) {
            const auto *router = source->getParentModule()->getParentModule();
            linkBytes[router->getIndex()][bin] += check_and_cast<const inet::Packet *>(value)->getByteLength();
        }
    }

    void receiveSignal(cComponent *source, simsignal_t signal, intval_t bytes, cObject *) override
    {
        const auto bin = simTime().inUnit(SIMTIME_S);
        if (signal != payloadSignal || bytes <= 0 || !recordBin(bin))
            return;
        const auto *subflow = dynamic_cast<const inet::tcp::SubflowConnection *>(source);
        if (!subflow || subflow->getLocalPort() < portBase)
            return;
        const int pair = subflow->getParentModule()->getParentModule()->getIndex();
        const int rank = (subflow->getLocalPort() - portBase) % portStride;
        if (rank > 0 && rank <= static_cast<int>(rankBytes.at(pair).size()))
            rankBytes[pair][rank - 1][bin] += bytes;
    }

    std::vector<Bins> competingDownloads() const
    {
        // The app queues the whole object at establishment. Keep zero-byte seconds
        // for established downloads with payload still outstanding at the end.
        std::vector<Bins> delivered(seconds);
        for (const auto& entry : flows) {
            const auto& flow = entry.second;
            if (flow.established < SIMTIME_ZERO)
                continue;
            auto end = duration;
            if (flow.completion >= SIMTIME_ZERO)
                end = std::min(end, flow.completion);
            if (flow.failure >= SIMTIME_ZERO)
                end = std::min(end, flow.failure);
            auto start = flow.established.inUnit(SIMTIME_S);
            if (SimTime(start, SIMTIME_S) < flow.established)
                ++start;
            auto sample = flow.deliveredBySecond.begin();
            for (size_t bin = start; bin < static_cast<size_t>(end.inUnit(SIMTIME_S)); ++bin) {
                while (sample != flow.deliveredBySecond.end() && sample->first < bin)
                    ++sample;
                delivered[bin].push_back(sample != flow.deliveredBySecond.end() && sample->first == bin
                        ? sample->second : 0);
            }
        }
        return delivered;
    }

    static void writeConnectionBin(std::ostream& out, Bins& delivered)
    {
        long double total = 0, squares = 0;
        size_t zero = 0;
        for (long double bytes : delivered) {
            total += bytes;
            squares += bytes * bytes;
            zero += bytes == 0;
        }
        out << ',' << delivered.size() << ',' << zero << ',' << total << ',' << squares;
        if (delivered.empty()) {
            out << ",0,0";
            return;
        }
        std::sort(delivered.begin(), delivered.end());
        auto quantile = [&](long double q) {
            const long double index = q * (delivered.size() - 1);
            const auto lower = static_cast<size_t>(index);
            const auto upper = std::min(lower + 1, delivered.size() - 1);
            return delivered[lower] + (index - lower) * (delivered[upper] - delivered[lower]);
        };
        out << ',' << quantile(0.10L) << ',' << quantile(0.90L);
    }

    void finish() override
    {
        if (drainTimer) {
            if (!arrivalsClosed || outstanding != 0)
                throw cRuntimeError("Workload ended before draining %zu downloads", outstanding);
            duration = simTime();
            resizeBins(binCount(duration));
        }
        std::ofstream flowOut(par("flowFile").stringValue()), binsOut(par("binFile").stringValue());
        flowOut << "flow_id,pair,offered_bytes,delivered_bytes,arrival_s,established_s,completion_s,failure_s\n";
        std::vector<int> ids;
        ids.reserve(flows.size());
        for (const auto& entry : flows)
            ids.push_back(entry.first);
        std::sort(ids.begin(), ids.end());
        for (int id : ids) {
            const auto& flow = flows.at(id);
            flowOut << id << ',' << flow.pair << ',' << flow.offered << ',' << flow.delivered << ','
                    << flow.arrival << ',' << flow.established << ',' << flow.completion << ',' << flow.failure << '\n';
        }
        binsOut << "start_s,end_s";
        for (size_t pair = 0; pair < pairBytes.size(); ++pair) {
            binsOut << ",pair_" << pair << "_app_bytes";
            for (size_t rank = 0; rank < rankBytes[pair].size(); ++rank)
                binsOut << ",pair_" << pair << "_rank_" << rank + 1 << "_rx_bytes";
        }
        for (size_t link = 0; link < linkBytes.size(); ++link)
            binsOut << ",link_" << link + 1 << "_wire_bytes";
        binsOut << ",competing_downloads,zero_goodput_downloads,connection_bytes,connection_bytes_squared"
                << ",connection_p10_bytes,connection_p90_bytes";
        auto connectionBins = competingDownloads();
        binsOut << '\n' << std::setprecision(std::numeric_limits<long double>::max_digits10);
        for (size_t bin = 0; bin < seconds; ++bin) {
            binsOut << bin << ',' << std::min(duration, SimTime(bin + 1, SIMTIME_S));
            for (size_t pair = 0; pair < pairBytes.size(); ++pair) {
                binsOut << ',' << pairBytes[pair][bin];
                for (const auto& rank : rankBytes[pair])
                    binsOut << ',' << rank[bin];
            }
            for (const auto& link : linkBytes)
                binsOut << ',' << link[bin];
            writeConnectionBin(binsOut, connectionBins[bin]);
            binsOut << '\n';
        }
        flowOut.close();
        binsOut.close();
        if (!flowOut || !binsOut)
            throw cRuntimeError("Failed to write evaluation workload results");
    }

  public:
    ~EvaluationWorkloadMetrics() override { cancelAndDelete(drainTimer); }
};

Define_Module(EvaluationWorkloadMetrics);

} // namespace mporbexperiments

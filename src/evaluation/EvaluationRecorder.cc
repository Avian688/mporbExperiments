// SPDX-License-Identifier: LGPL-3.0-or-later
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <limits>
#include <string>
#include <vector>

#include <omnetpp.h>
#include "inet/common/InitStages.h"
#include "inet/common/Simsignals.h"
#include "inet/common/packet/Packet.h"
#include "../../../mporb/src/transportlayer/tcp/flavours/MpOrbOmega.h"
#include "../../../mptcp/src/transportlayer/tcp/SubflowConnection.h"

namespace mporbexperiments {

using namespace omnetpp;

class EvaluationRecorder : public cSimpleModule, public cListener
{
    static constexpr double MISSING = std::numeric_limits<double>::quiet_NaN();
    using ByteBins = std::vector<uint64_t>;

    struct MeanBin {
        double total = 0;
        uint32_t count = 0;

        void add(double sample) { total += sample; ++count; }
        double average() const { return count ? total / count : MISSING; }
    };

    struct BoostBin {
        uint64_t cwnd = 0;
        double minU = MISSING;
        uint64_t proposedBytes = 0;
        uint64_t restoredBytes = 0;
        uint32_t proposedUpdates = 0;
        uint32_t restoredUpdates = 0;
    };

    struct ShuffleBin {
        double added = 0;
        double removed = 0;
        uint32_t count = 0;
    };

    struct WindowBin {
        uint64_t commits = 0, boostProposals = 0, grants = 0, budgetClippedGrants = 0;
        int64_t alphaRemoved = 0, appliedPositive = 0, appliedNegative = 0;
        double requestedPositive = 0, requestedNegative = 0;

        void add(const inet::tcp::MpOrbWindowUpdate& update)
        {
            ++commits;
            boostProposals += update.omegaProposed > 0;
            alphaRemoved += update.alphaRemoved;
            grants += update.deltaGrants;
            budgetClippedGrants += update.deltaBudgetClipped;
            requestedPositive += std::max(0., update.deltaPendingWholeBytes);
            requestedNegative += std::max(0., -update.deltaPendingWholeBytes);
            const int64_t applied = static_cast<int64_t>(update.cwndAfter) - update.windowBeforeShuffle;
            appliedPositive += std::max<int64_t>(0, applied);
            appliedNegative += std::max<int64_t>(0, -applied);
        }
    };

    struct PathMetrics {
        ByteBins received;
        std::vector<MeanBin> rtt;
        std::vector<BoostBin> boost;
        std::vector<ShuffleBin> shuffle;
        std::vector<WindowBin> windows;
        int tracedSubflow = -1;
        uint64_t lastPrintedCwnd = 0;
    };

    int connections = 0;
    int passivePort = 0;
    int64_t interval = 0;
    int64_t end = 0;
    simsignal_t payloadSignal = SIMSIGNAL_NULL;
    simsignal_t rttSignal = SIMSIGNAL_NULL;
    simsignal_t cwndSignal = SIMSIGNAL_NULL;
    simsignal_t utilizationSignal = SIMSIGNAL_NULL;
    simsignal_t omegaSignal = SIMSIGNAL_NULL;
    simsignal_t deltaSignal = SIMSIGNAL_NULL;
    simsignal_t nominalRateSignal = SIMSIGNAL_NULL;
    std::vector<ByteBins> appBytes;
    std::vector<ByteBins> legacyRankBytes;
    std::vector<ByteBins> coreBytes;
    std::vector<ByteBins> coreDrops;
    std::vector<ByteBins> accessBytes;
    std::vector<std::vector<PathMetrics>> paths;
    std::vector<std::vector<double>> nominalRates;

    int numInitStages() const override { return inet::NUM_INIT_STAGES; }

    void watchLinks(const char *name, int count, size_t bins, std::vector<ByteBins>& bytes)
    {
        bytes.assign(count, ByteBins(bins));
        for (int i = 0; i < count; ++i)
            getParentModule()->getSubmodule(name, i)->getSubmodule("ppp", 0)->getSubmodule("ppp")
                    ->subscribe(inet::packetSentToLowerSignal, this);
    }

    void initialize(int stage) override
    {
        if (stage != inet::INITSTAGE_LAST || !par("enabled").boolValue())
            return;
        connections = par("numConnections").intValue();
        const int legacyRanks = par("firstConnectionRanks").intValue();
        passivePort = par("passivePort").intValue();
        interval = SimTime(par("interval")).raw();
        end = SimTime::parse(getEnvir()->getConfig()->getConfigValue("sim-time-limit")).raw();
        const bool pathMetrics = par("recordPathMetrics").boolValue();
        const bool mechanismA = par("recordMechanismA").boolValue();
        const bool mechanismB = par("recordMechanismB").boolValue();
        const bool windowUpdates = par("recordWindowUpdates").boolValue();
        if (connections <= 0 || legacyRanks < 0 || interval <= 0 || end <= 0 ||
                ((mechanismA || mechanismB) && !pathMetrics) || (windowUpdates && !mechanismA))
            throw cRuntimeError("Invalid evaluation endpoint recorder configuration");
        const auto bins = (end + interval - 1) / interval;
        auto *network = getParentModule();
        appBytes.assign(connections, ByteBins(bins));
        for (int connection = 0; connection < connections; ++connection)
            network->getSubmodule("server", connection)->getSubmodule("app", 0)
                    ->subscribe(inet::packetReceivedSignal, this);
        if (par("recordCoreLinks").boolValue())
            watchLinks("left", network->par("bottlenecks").intValue(), bins, coreBytes);
        if (windowUpdates) {
            coreDrops.assign(coreBytes.size(), ByteBins(bins));
            for (size_t link = 0; link < coreDrops.size(); ++link)
                network->getSubmodule("left", link)->getSubmodule("ppp", 0)->getSubmodule("queue")
                        ->subscribe(inet::packetDroppedSignal, this);
        }
        if (par("recordAccessLinks").boolValue())
            watchLinks("entry", connections, bins, accessBytes);
        if (!pathMetrics) {
            if (legacyRanks) {
                legacyRankBytes.assign(legacyRanks, ByteBins(bins));
                payloadSignal = registerSignal("tcpRcvPayloadBytes");
                network->getSubmodule("server", 0)->getSubmodule("tcp")->subscribe(payloadSignal, this);
            }
            return;
        }

        const auto *layout = check_and_cast<const cValueArray *>(network->par("paths").objectValue());
        paths.resize(connections);
        payloadSignal = registerSignal("tcpRcvPayloadBytes");
        rttSignal = registerSignal("rtt");
        if (mechanismA) {
            cwndSignal = registerSignal("cwnd");
            utilizationSignal = registerSignal("U");
            omegaSignal = registerSignal("omegaAdditionalIncrease");
        }
        if (mechanismB) {
            deltaSignal = registerSignal("mpOrbDeltaAppliedShuffle");
            nominalRateSignal = registerSignal("mpOrbDeltaConnectionRate");
            nominalRates.assign(connections, std::vector<double>(bins, MISSING));
        }
        for (int connection = 0; connection < connections; ++connection) {
            const auto *ranks = check_and_cast<const cValueArray *>(layout->get(connection).objectValue());
            auto& connectionPaths = paths[connection];
            connectionPaths.resize(ranks->size());
            for (auto& path : connectionPaths) {
                path.received.resize(bins);
                path.rtt.resize(bins);
                if (mechanismA)
                    path.boost.resize(bins);
                if (mechanismB)
                    path.shuffle.resize(bins);
                if (windowUpdates)
                    path.windows.resize(bins);
            }
            network->getSubmodule("server", connection)->getSubmodule("tcp")->subscribe(payloadSignal, this);
            auto *tcp = network->getSubmodule("client", connection)->getSubmodule("tcp");
            tcp->subscribe(rttSignal, this);
            if (mechanismA) {
                tcp->subscribe(cwndSignal, this);
                tcp->subscribe(utilizationSignal, this);
                tcp->subscribe(omegaSignal, this);
                tcp->subscribe(inet::tcp::MpOrbSemiCoupledAlpha::windowUpdateSignal, this);
            }
            if (mechanismB) {
                tcp->subscribe(deltaSignal, this);
                tcp->subscribe(nominalRateSignal, this);
            }
        }
    }

    PathMetrics *findPath(const inet::tcp::SubflowConnection& subflow, bool sender)
    {
        const int connection = subflow.getParentModule()->getParentModule()->getIndex();
        const int rank = (sender ? subflow.getRemotePort() : subflow.getLocalPort()) - passivePort;
        if (connection < 0 || connection >= static_cast<int>(paths.size()) || rank <= 0 ||
                rank > static_cast<int>(paths[connection].size()))
            return nullptr;
        return &paths[connection][rank - 1];
    }

    void receiveSignal(cComponent *source, simsignal_t signal, cObject *value, cObject *) override
    {
        const auto now = simTime().raw();
        if (now >= end)
            return;
        const auto bin = now / interval;
        if (signal == inet::packetReceivedSignal) {
            // Sink threads emit after delivery and propagate the signal to their app.
            const auto *module = check_and_cast<cModule *>(source);
            const int connection = module->getParentModule()->getParentModule()->getIndex();
            appBytes.at(connection)[bin] += check_and_cast<inet::Packet *>(value)->getByteLength();
        }
        else if (signal == inet::packetSentToLowerSignal) {
            const auto *module = check_and_cast<cModule *>(source);
            const auto *router = module->getParentModule()->getParentModule();
            auto& bytes = router->isName("left") ? coreBytes : accessBytes;
            // Count outgoing PPP frame bytes in the bin in which transmission starts.
            bytes.at(router->getIndex())[bin] += check_and_cast<inet::Packet *>(value)->getByteLength();
        }
        else if (signal == inet::packetDroppedSignal) {
            const auto *queue = check_and_cast<cModule *>(source);
            const auto *router = queue->getParentModule()->getParentModule();
            ++coreDrops.at(router->getIndex())[bin];
        }
        else if (signal == inet::tcp::MpOrbSemiCoupledAlpha::windowUpdateSignal) {
            const auto *subflow = check_and_cast<const inet::tcp::SubflowConnection *>(source);
            auto *path = findPath(*subflow, true);
            if (!path)
                return;
            const auto& update = *check_and_cast<const inet::tcp::MpOrbWindowUpdate *>(value);
            if (update.omegaRestored > 0) {
                auto& boost = path->boost[bin];
                boost.restoredBytes += update.omegaRestored;
                ++boost.restoredUpdates;
            }
            if (!path->windows.empty())
                path->windows[bin].add(update);
        }
    }

    void recordInteger(cComponent *source, simsignal_t signal, uint64_t value)
    {
        const auto now = simTime().raw();
        if (!value || now >= end)
            return;
        const auto *subflow = dynamic_cast<const inet::tcp::SubflowConnection *>(source);
        if (!subflow)
            return;
        const auto bin = now / interval;
        if (signal == payloadSignal && !legacyRankBytes.empty()) {
            const int rank = subflow->getLocalPort() - passivePort;
            if (rank >= 1 && rank <= static_cast<int>(legacyRankBytes.size()))
                legacyRankBytes[rank - 1][bin] += value;
            return;
        }
        if (auto *path = findPath(*subflow, signal != payloadSignal)) {
            if (signal == payloadSignal)
                path->received[bin] += value;
            else if (signal == cwndSignal)
                path->boost[bin].cwnd = value;
            else if (signal == omegaSignal) {
                auto& boost = path->boost[bin];
                boost.proposedBytes += value;
                ++boost.proposedUpdates;
            }
        }
    }

    void receiveSignal(cComponent *source, simsignal_t signal, intval_t value, cObject *) override
    {
        if (value > 0)
            recordInteger(source, signal, value);
    }

    void receiveSignal(cComponent *source, simsignal_t signal, uintval_t value, cObject *) override
    {
        recordInteger(source, signal, value);
    }

    void receiveSignal(cComponent *source, simsignal_t signal, const SimTime& value, cObject *) override
    {
        if (signal == rttSignal)
            recordRtt(source, value.dbl());
    }

    void recordRtt(cComponent *source, double value)
    {
        const auto now = simTime().raw();
        if (!(value > 0) || !std::isfinite(value) || now >= end)
            return;
        const auto *subflow = dynamic_cast<const inet::tcp::SubflowConnection *>(source);
        if (subflow)
            if (auto *path = findPath(*subflow, true))
                path->rtt[now / interval].add(value);
    }

    void receiveSignal(cComponent *source, simsignal_t signal, double value, cObject *) override
    {
        const auto now = simTime().raw();
        if (!std::isfinite(value) || now >= end)
            return;
        if (signal == rttSignal) {
            recordRtt(source, value);
            return;
        }
        auto *subflow = dynamic_cast<inet::tcp::SubflowConnection *>(source);
        auto *path = subflow ? findPath(*subflow, true) : nullptr;
        if (!path)
            return;
        const auto bin = now / interval;
        if (signal == utilizationSignal) {
            auto& boost = path->boost[bin];
            boost.minU = std::fmin(boost.minU, value);
            if (path->tracedSubflow != subflow->getId()) {
                // Enable the existing commit trace before the first window update using this U.
                if (auto *omega = dynamic_cast<inet::tcp::MpOrbOmega *>(subflow->getTcpAlgorithm()))
                    omega->enableWindowUpdateTrace();
                else if (auto *plus = dynamic_cast<inet::tcp::MpOrbOmegaPlus *>(subflow->getTcpAlgorithm()))
                    plus->enableWindowUpdateTrace();
                path->tracedSubflow = subflow->getId();
            }
        }
        else if (signal == deltaSignal) {
            auto& shuffle = path->shuffle[bin];
            shuffle.added += std::max(0., value);
            shuffle.removed += std::max(0., -value);
            ++shuffle.count;
        }
        else if (signal == nominalRateSignal) {
            const int connection = subflow->getParentModule()->getParentModule()->getIndex();
            nominalRates[connection][bin] = value;
        }
    }

    void writeHeader(std::ostream& out) const
    {
        out << "start_s,end_s";
        for (int connection = 0; connection < connections; ++connection)
            out << ",connection_" << connection << "_bytes";
        for (size_t rank = 1; rank <= legacyRankBytes.size(); ++rank)
            out << ",a_rank_" << rank << "_rx_bytes";
        for (size_t connection = 0; connection < paths.size(); ++connection) {
            const auto& connectionPaths = paths[connection];
            for (size_t rank = 0; rank < connectionPaths.size(); ++rank) {
                const std::string prefix = ",connection_" + std::to_string(connection) + "_rank_" + std::to_string(rank + 1);
                const auto& path = connectionPaths[rank];
                out << prefix << "_rx_bytes" << prefix << "_rtt_s";
                if (!path.boost.empty())
                    out << prefix << "_cwnd_bytes" << prefix << "_u_min" << prefix << "_omega_ai_bytes"
                        << prefix << "_omega_boost_updates" << prefix << "_omega_applied_bytes" << prefix << "_omega_applied_updates";
                if (!path.shuffle.empty())
                    out << prefix << "_delta_added_bps" << prefix << "_delta_removed_bps";
                if (!path.windows.empty())
                    out << prefix << "_window_commits" << prefix << "_boost_proposals" << prefix << "_alpha_removed_bytes"
                        << prefix << "_delta_grants" << prefix << "_delta_budget_clipped_grants"
                        << prefix << "_delta_requested_positive_bytes" << prefix << "_delta_requested_negative_bytes"
                        << prefix << "_delta_applied_positive_bytes" << prefix << "_delta_applied_negative_bytes";
            }
        }
        for (size_t connection = 0; connection < nominalRates.size(); ++connection)
            out << ",connection_" << connection << "_nominal_tx_bps";
        for (size_t link = 1; link <= coreBytes.size(); ++link)
            out << ",link_" << link << "_tx_bytes";
        for (size_t link = 1; link <= coreDrops.size(); ++link)
            out << ",link_" << link << "_drop_packets";
        for (size_t link = 0; link < accessBytes.size(); ++link)
            out << ",access_" << link << "_tx_bytes";
        out << '\n';
    }

    void writeBin(std::ostream& out, size_t bin)
    {
        for (const auto& bytes : appBytes)
            out << ',' << bytes[bin];
        for (const auto& bytes : legacyRankBytes)
            out << ',' << bytes[bin];
        for (auto& connection : paths)
            for (auto& path : connection) {
                out << ',' << path.received[bin] << ',' << path.rtt[bin].average();
                if (!path.boost.empty()) {
                    const auto& boost = path.boost[bin];
                    if (boost.cwnd)
                        path.lastPrintedCwnd = boost.cwnd;
                    out << ',' << (path.lastPrintedCwnd ? static_cast<double>(path.lastPrintedCwnd) : MISSING)
                        << ',' << boost.minU << ',' << boost.proposedBytes << ',' << boost.proposedUpdates
                        << ',' << boost.restoredBytes << ',' << boost.restoredUpdates;
                }
                if (!path.shuffle.empty()) {
                    const auto& shuffle = path.shuffle[bin];
                    out << ',' << (shuffle.count ? shuffle.added / shuffle.count : 0)
                        << ',' << (shuffle.count ? shuffle.removed / shuffle.count : 0);
                }
                if (!path.windows.empty()) {
                    const auto& window = path.windows[bin];
                    out << ',' << window.commits << ',' << window.boostProposals << ',' << window.alphaRemoved
                        << ',' << window.grants << ',' << window.budgetClippedGrants
                        << ',' << window.requestedPositive << ',' << window.requestedNegative
                        << ',' << window.appliedPositive << ',' << window.appliedNegative;
                }
            }
        for (const auto& rates : nominalRates)
            out << ',' << rates[bin];
        for (const auto& bytes : coreBytes)
            out << ',' << bytes[bin];
        for (const auto& drops : coreDrops)
            out << ',' << drops[bin];
        for (const auto& bytes : accessBytes)
            out << ',' << bytes[bin];
        out << '\n';
    }

    void finish() override
    {
        if (!par("enabled").boolValue())
            return;
        std::ofstream out(par("outputFile").stringValue());
        out << std::setprecision(12);
        writeHeader(out);
        for (int64_t start = 0, bin = 0; start < end; start += interval, ++bin) {
            out << SimTime::fromRaw(start) << ',' << SimTime::fromRaw(std::min(start + interval, end));
            writeBin(out, bin);
        }
        out.close();
        if (!out)
            throw cRuntimeError("Failed to write evaluation counters");
    }
};

Define_Module(EvaluationRecorder);

} // namespace mporbexperiments

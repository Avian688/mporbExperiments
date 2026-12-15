// SPDX-License-Identifier: LGPL-3.0-or-later
#include "../workload/WorkloadObserver.h"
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
    struct Flow {
        int pair;
        int64_t offered;
        simtime_t arrival;
        int64_t delivered = 0;
        simtime_t established = -1;
        simtime_t completion = -1;
        simtime_t failure = -1;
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

    void endWhenDrained()
    {
        // End just after the last byte arrives so its bin has positive width.
        if (arrivalsClosed && outstanding == 0 && !drainTimer->isScheduled())
            scheduleAt(simTime() + SimTime::fromRaw(1), drainTimer);
    }

    void handleMessage(cMessage *) override
    {
        if (arrivalsClosed)
            endSimulation();
        arrivalsClosed = true;
        endWhenDrained();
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

    void connectionEstablished(int id) override { flows.at(id).established = simTime(); }

    void receiveBytes(int id, int64_t bytes) override
    {
        auto& flow = flows.at(id);
        flow.delivered += bytes;
        if (flow.delivered == flow.offered) {
            flow.completion = simTime();
            if (flow.failure < SIMTIME_ZERO) {
                --outstanding;
                endWhenDrained();
            }
        }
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
        if (flow.failure < SIMTIME_ZERO) {
            flow.failure = simTime();
            if (flow.completion < SIMTIME_ZERO) {
                --outstanding;
                endWhenDrained();
            }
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

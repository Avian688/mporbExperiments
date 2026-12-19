#include <algorithm>
#include <fstream>
#include <iomanip>
#include <limits>
#include <map>
#include <set>
#include <utility>
#include <vector>

#include "networklayer/configurator/ipv4/LeoIpv4NetworkConfigurator.h"

using namespace omnetpp;

class PathAvailabilityConfigurator : public inet::LeoIpv4NetworkConfigurator
{
  private:
    struct CoreRoutes {
        double shortestRttMs = 0;
        std::vector<double> rankedRttMs;
        std::vector<std::vector<int32_t>> nodeIds; // Shortest path first, then the ranked disjoint paths.
    };

    void writeNodes(const std::vector<int32_t>& nodeIds);

    std::vector<int> siteNodes;
    std::vector<int> siteAttachments;
    std::vector<std::pair<int, int>> pairs;
    std::ofstream samples;
    std::ofstream attachments;
    std::ofstream paths;
    simtime_t nextSample;
    simtime_t sampleInterval;
    int maxPaths = 0;

  protected:
    void initialize(int stage) override;
    void finish() override;

  public:
    void setGroundStationsWithEndpoints() override;
    void updateForwardingStates(simtime_t time) override;
};

Define_Module(PathAvailabilityConfigurator);

void PathAvailabilityConfigurator::initialize(int stage)
{
    LeoIpv4NetworkConfigurator::initialize(stage);
    if (stage != inet::INITSTAGE_LOCAL)
        return;

    sampleInterval = par("sampleInterval");
    nextSample = par("sampleOffset");
    if (sampleInterval <= SIMTIME_ZERO || nextSample < SIMTIME_ZERO || nextSample >= sampleInterval)
        throw cRuntimeError("The path sample offset must fall within the sampling interval");
    maxPaths = par("numOfKPaths");

    auto *network = getParentModule();
    const int siteCount = network->par("numOfUserTerminals").intValue();
    for (int index = 0; index < siteCount; ++index) {
        auto *terminal = network->getSubmodule("userTerminal", index);
        siteNodes.push_back(getNodeModuleGraphId(terminal->getFullName()));
    }

    std::ifstream input(par("pairFile").stringValue());
    if (!input)
        throw cRuntimeError("Could not open the path availability pair list");
    std::set<std::pair<int, int>> uniquePairs;
    int source, destination;
    while (input >> source) {
        if (!(input >> destination) || source < 0 || source >= destination || destination >= siteCount ||
                !uniquePairs.emplace(source, destination).second)
            throw cRuntimeError("Invalid or repeated terminal pair in the path availability pair list");
        pairs.emplace_back(source, destination);
    }
    if (!input.eof() || pairs.empty())
        throw cRuntimeError("The path availability pair list is empty or malformed");

    samples.exceptions(std::ios::badbit | std::ios::failbit);
    samples.open(par("sampleFile").stringValue());
    samples << "time_s,pair_id,state,path_count,shortest_rtt_ms";
    for (int rank = 1; rank <= maxPaths; ++rank)
        samples << ",rank" << rank << "_rtt_ms";
    samples << '\n' << std::fixed << std::setprecision(6);

    attachments.exceptions(std::ios::badbit | std::ios::failbit);
    attachments.open(par("attachmentFile").stringValue());
    attachments << "time_s,site_id,old_satellite,new_satellite\n";

    const std::string pathFile = par("pathFile").stdstringValue();
    if (!pathFile.empty()) {
        paths.exceptions(std::ios::badbit | std::ios::failbit);
        paths.open(pathFile);
        paths << "time_s,pair_id,rank,nodes\n";
    }
}

void PathAvailabilityConfigurator::writeNodes(const std::vector<int32_t>& nodeIds)
{
    // Satellites come first in the routing graph, then the gateways.
    for (size_t index = 0; index < nodeIds.size(); ++index) {
        const int32_t node = nodeIds[index];
        paths << (index ? " " : "") << (node < static_cast<int32_t>(numOfSats) ? 's' : 'g')
              << (node < static_cast<int32_t>(numOfSats) ? node : node - static_cast<int32_t>(numOfSats));
    }
}

void PathAvailabilityConfigurator::setGroundStationsWithEndpoints()
{
    LeoIpv4NetworkConfigurator::setGroundStationsWithEndpoints();
    if (siteAttachments.empty())
        siteAttachments.assign(siteNodes.size(), -2); // First observation, including initially unreachable sites.
    for (size_t site = 0; site < siteNodes.size(); ++site) {
        const int satellite = getGroundStationFromEndPoint(siteNodes[site]);
        if (siteAttachments[site] != satellite) {
            attachments << simTime().str() << ',' << site << ',' << siteAttachments[site] << ',' << satellite << '\n';
            siteAttachments[site] = satellite;
        }
    }
}

void PathAvailabilityConfigurator::updateForwardingStates(simtime_t time)
{
    if (time < nextSample)
        return;
    nextSample += sampleInterval;
    rebuildCurrentPathTopology();
    const auto& graph = getCurrentPathTopology();
    std::map<std::pair<int, int>, CoreRoutes> byCorePair;
    std::vector<double> accessDelays(siteNodes.size(), 0);
    for (size_t site = 0; site < siteNodes.size(); ++site)
        if (siteAttachments[site] >= 0)
            accessDelays[site] = getEndpointAccessOneWayDelayMs(siteNodes[site]);

    const double noRttLimit = std::numeric_limits<double>::max();
    const inet::leoRouting::KShortestPathOptions shortestOptions{1, noRttLimit, false};
    const inet::leoRouting::KShortestPathOptions disjointOptions{maxPaths, noRttLimit, true};
    const auto sampleTime = time.str();
    for (size_t pairId = 0; pairId < pairs.size(); ++pairId) {
        const auto [first, second] = pairs[pairId];
        const int source = siteAttachments[first];
        const int destination = siteAttachments[second];
        const double accessRttMs = 2 * (accessDelays[first] + accessDelays[second]);
        const char *state = "offline";
        CoreRoutes direct;
        const CoreRoutes *routes = &direct;
        if (source >= 0 && destination >= 0) {
            if (source == destination) {
                state = "direct";
                direct.rankedRttMs.push_back(0);
            }
            else {
                auto entry = byCorePair.try_emplace(std::minmax(source, destination));
                auto& core = entry.first->second;
                if (entry.second) {
                    const auto [a, b] = entry.first->first;
                    const auto disjoint = graph.findPaths(a, b, disjointOptions);
                    for (const auto& path : disjoint)
                        core.rankedRttMs.push_back(path.rttMs);
                    if (!disjoint.empty()) {
                        const auto shortest = graph.findPaths(a, b, shortestOptions).at(0);
                        core.shortestRttMs = shortest.rttMs;
                        if (paths.is_open()) {
                            core.nodeIds.push_back(shortest.nodeIds);
                            for (const auto& path : disjoint)
                                core.nodeIds.push_back(path.nodeIds);
                        }
                    }
                }
                routes = &core;
                state = core.rankedRttMs.empty() ? "unreachable" : "core";
            }
        }

        samples << sampleTime << ',' << pairId << ',' << state << ',' << routes->rankedRttMs.size() << ',';
        if (!routes->rankedRttMs.empty())
            samples << routes->shortestRttMs + accessRttMs;
        for (int rank = 0; rank < maxPaths; ++rank) {
            samples << ',';
            if (rank < static_cast<int>(routes->rankedRttMs.size()))
                samples << routes->rankedRttMs[rank] + accessRttMs;
        }
        samples << '\n';
        for (size_t rank = 0; paths.is_open() && rank < routes->nodeIds.size(); ++rank) {
            // Rank 0 is the shortest path. Write each path from the first site's satellite to the second's.
            auto nodeIds = routes->nodeIds[rank];
            if (!nodeIds.empty() && nodeIds.front() != source)
                std::reverse(nodeIds.begin(), nodeIds.end());
            paths << sampleTime << ',' << pairId << ',' << rank << ',';
            writeNodes(nodeIds);
            paths << '\n';
        }
    }
}

void PathAvailabilityConfigurator::finish()
{
    samples.close();
    attachments.close();
    if (paths.is_open())
        paths.close();
    LeoIpv4NetworkConfigurator::finish();
}

// SPDX-License-Identifier: LGPL-3.0-or-later
#include <cstring>
#include <memory>
#include <vector>

#include <omnetpp.h>
#include "inet/common/InitStages.h"
#include "inet/common/scenario/IScriptable.h"
#include "inet/networklayer/common/NetworkInterface.h"
#include "inet/networklayer/ipv4/Ipv4RoutingTable.h"

namespace mporbexperiments {

using namespace omnetpp;
using namespace inet;

class EvaluationRouteSteering : public cSimpleModule, public IScriptable
{
    int connections = 0;
    int lanes = 0;
    bool sharedAccess = false;
    std::vector<int> ranks;

    int numInitStages() const override { return NUM_INIT_STAGES; }

    void initialize(int stage) override
    {
        if (stage != INITSTAGE_LAST)
            return;
        auto *network = getParentModule();
        connections = network->par("numConnections").intValue();
        lanes = network->par("bottlenecks").intValue();
        sharedAccess = check_and_cast<cValueArray *>(network->par("accessMbps").objectValue())->size() != 0;
        for (int connection = 0; connection < connections; ++connection)
            ranks.push_back(network->getSubmodule("client", connection)->gateSize("pppg"));
        setPaths(*check_and_cast<cValueArray *>(network->par("paths").objectValue()));
    }

    void processCommand(const cXMLElement& command) override
    {
        const char *paths = command.getAttribute("paths");
        if (std::strcmp(command.getTagName(), "set-paths") != 0 || !paths)
            throw cRuntimeError("Expected a set-paths command with a paths array");
        cDynamicExpression expression;
        expression.parseNedExpr(paths);
        std::unique_ptr<cObject> value(expression.evaluate(static_cast<cComponent *>(nullptr)).objectValue());
        setPaths(*check_and_cast<cValueArray *>(value.get()));
    }

    static NetworkInterface *port(cModule *node, int index)
    {
        return check_and_cast<NetworkInterface *>(node->getSubmodule("ppp", index));
    }

    static void route(cModule *node, Ipv4Address address, int ppp)
    {
        auto *routing = check_and_cast<Ipv4RoutingTable *>(node->getSubmodule("ipv4")->getSubmodule("routingTable"));
        auto *interface = port(node, ppp);
        auto *existing = routing->findBestMatchingRoute(address);
        if (existing && existing->getPrefixLength() == 32) {
            existing->setInterface(interface);
            existing->setGateway(Ipv4Address::UNSPECIFIED_ADDRESS);
        }
        else {
            auto *hostRoute = new Ipv4Route();
            hostRoute->setDestination(address);
            hostRoute->setPrefixLength(32);
            hostRoute->setInterface(interface);
            routing->addRoute(hostRoute);
        }
    }

    void setPaths(const cValueArray& paths)
    {
        if (paths.size() != connections)
            throw cRuntimeError("Expected a path list for each of %d connections", connections);
        std::vector<std::vector<int>> assignment(connections);
        for (int c = 0; c < connections; ++c) {
            const auto *choices = check_and_cast<const cValueArray *>(paths.get(c).objectValue());
            if (choices->size() != ranks[c])
                throw cRuntimeError("Expected %d lanes for connection %d", ranks[c], c);
            std::vector<bool> used(lanes);
            for (int rank = 0; rank < ranks[c]; ++rank) {
                const auto lane = choices->get(rank).intValue();
                if (lane < 0 || lane >= lanes || used[lane])
                    throw cRuntimeError("Path assignment must use valid distinct lanes for connection %d", c);
                used[lane] = true;
                assignment[c].push_back(lane);
            }
        }

        auto *network = getParentModule();
        for (int c = 0; c < connections; ++c) {
            auto *client = network->getSubmodule("client", c);
            auto *server = network->getSubmodule("server", c);
            auto *ingress = network->getSubmodule("ingress", c);
            auto *egress = network->getSubmodule("egress", c);
            auto *entry = sharedAccess ? network->getSubmodule("entry", c) : nullptr;
            for (int rank = 0; rank < ranks[c]; ++rank) {
                auto source = port(client, rank)->getIpv4Address();
                auto destination = port(server, rank)->getIpv4Address();
                const int lane = assignment[c][rank];
                route(client, destination, rank);
                route(server, source, rank);
                if (entry) {
                    route(entry, destination, 0);
                    route(entry, source, 1 + rank);
                }
                route(ingress, destination, lane);
                route(ingress, source, lanes + (entry ? 0 : rank));
                route(egress, source, lane);
                route(egress, destination, lanes + rank);
                // Keep delivery routes on every lane so queued packets can finish on old routes.
                // A reconnect also restores the core-port routes removed when the interface went down.
                for (int b = 0; b < lanes; ++b) {
                    auto *left = network->getSubmodule("left", b);
                    auto *right = network->getSubmodule("right", b);
                    route(left, source, 1 + c);
                    route(left, destination, 0);
                    route(right, source, 0);
                    route(right, destination, 1 + c);
                }
            }
        }
    }
};

Define_Module(EvaluationRouteSteering);

} // namespace mporbexperiments

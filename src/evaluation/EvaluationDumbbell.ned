package mporbexperiments.evaluation;

import inet.common.scenario.ScenarioManager;
import inet.node.inet.Router;
import inet.node.inet.StandardHost;
import tcppaced.networklayer.configurator.ipv4.AutoNetworkConfigurator;
import ned.DatarateChannel;

network EvaluationDumbbell
{
    parameters:
        int numConnections;
        int bottlenecks;
        int rankSlots;
        object paths; // Zero-based bottleneck indices, indexed by connection and rank.
        object rttMs; // Base RTT indexed by connection and rank.
        bool routed = default(false);
        object accessMbps = default([]); // One shared sender access rate per connection, when present.
    submodules:
        client[numConnections]: StandardHost {
            numPppInterfaces = size(get(parent.paths, index));
        }
        server[numConnections]: StandardHost {
            numPppInterfaces = size(get(parent.paths, index));
        }
        left[bottlenecks]: Router {
            parameters:
                numPppInterfaces = 1 + parent.numConnections * (parent.routed ? 1 : parent.rankSlots);
        }
        right[bottlenecks]: Router {
            parameters:
                numPppInterfaces = 1 + parent.numConnections * (parent.routed ? 1 : parent.rankSlots);
        }
        ingress[numConnections]: Router if routed {
            numPppInterfaces = parent.bottlenecks + (size(parent.accessMbps) > 0 ? 1 : size(get(parent.paths, index)));
        }
        egress[numConnections]: Router if routed {
            numPppInterfaces = parent.bottlenecks + size(get(parent.paths, index));
        }
        entry[numConnections]: Router if routed && size(accessMbps) > 0 {
            numPppInterfaces = 1 + size(get(parent.paths, index));
        }
        configurator: AutoNetworkConfigurator;
        scenarioManager: ScenarioManager;
        recorder: EvaluationRecorder;
        routeSteering: EvaluationRouteSteering if routed;
    connections allowunconnected:
        for b=0..bottlenecks-1 {
            left[b].pppg[0] <--> DatarateChannel { datarate = 100Mbps; delay = 0.5ms; } <--> right[b].pppg[0];
        }
        for c=0..numConnections-1, for p=0..size(get(paths,c))-1 {
            client[c].pppg[p] <--> DatarateChannel { datarate = 10Gbps; delay = (get(get(parent.rttMs,c),p) - 1) * 0.25ms; }
                <--> left[get(get(paths,c),p)].pppg[1+c*rankSlots+p] if !routed;
            right[get(get(paths,c),p)].pppg[1+c*rankSlots+p]
                <--> DatarateChannel { datarate = 10Gbps; delay = (get(get(parent.rttMs,c),p) - 1) * 0.25ms; } <--> server[c].pppg[p] if !routed;
            client[c].pppg[p] <--> DatarateChannel { datarate = 10Gbps; delay = (get(get(parent.rttMs,c),p) - 1) * 0.25ms; }
                <--> ingress[c].pppg[bottlenecks+p] if routed && size(accessMbps) == 0;
            client[c].pppg[p] <--> DatarateChannel { datarate = 10Gbps; delay = (get(get(parent.rttMs,c),p) - 1) * 0.25ms; }
                <--> entry[c].pppg[1+p] if routed && size(accessMbps) > 0;
            egress[c].pppg[bottlenecks+p]
                <--> DatarateChannel { datarate = 10Gbps; delay = (get(get(parent.rttMs,c),p) - 1) * 0.25ms; } <--> server[c].pppg[p] if routed;
        }
        for c=0..numConnections-1 {
            entry[c].pppg[0] <--> DatarateChannel { datarate = get(parent.accessMbps,c) * 1Mbps; }
                <--> ingress[c].pppg[bottlenecks] if routed && size(accessMbps) > 0;
        }
        for c=0..numConnections-1, for b=0..bottlenecks-1 {
            ingress[c].pppg[b] <--> DatarateChannel { datarate = 10Gbps; } <--> left[b].pppg[1+c] if routed;
            right[b].pppg[1+c] <--> DatarateChannel { datarate = 10Gbps; } <--> egress[c].pppg[b] if routed;
        }
}

package mporbexperiments.evaluation;

import inet.common.scenario.ScenarioManager;
import inet.node.inet.Router;
import inet.node.inet.StandardHost;
import tcppaced.networklayer.configurator.ipv4.AutoNetworkConfigurator;
import ned.DatarateChannel;

// Compact OLIA Scenario B. Blue uses X or T. Red uses T or X followed by T.
network EvaluationPareto
{
    parameters:
        int numConnections;
        int bottlenecks;
        object paths; // First bottleneck on each subflow, indexed by connection and rank.
        @display("bgb=1050,650");
    types:
        channel Access extends DatarateChannel { datarate = 10Gbps; }
    submodules:
        client[numConnections]: StandardHost;
        server[numConnections]: StandardHost;
        left[bottlenecks]: Router;
        right[bottlenecks]: Router;
        blueXExit: Router;
        blueTExit: Router;
        redXExit: Router;
        redTExit: Router;
        configurator: AutoNetworkConfigurator;
        scenarioManager: ScenarioManager;
        recorder: EvaluationRecorder;
    connections:
        // Each core link occupies PPP slot zero for queue setup and recording.
        left[0].pppg++ <--> DatarateChannel { datarate = 27Mbps; } <--> right[0].pppg++;
        left[1].pppg++ <--> DatarateChannel { datarate = 36Mbps; } <--> right[1].pppg++;
        right[0].pppg++ <--> Access { delay = 10ms; } <--> left[1].pppg++;
        right[0].pppg++ <--> Access <--> blueXExit.pppg++;
        right[1].pppg++ <--> Access <--> blueTExit.pppg++;
        right[1].pppg++ <--> Access <--> redTExit.pppg++;
        right[1].pppg++ <--> Access <--> redXExit.pppg++;

        // Interface order matches subflow rank. Every route has a 50 ms base RTT.
        for c=0..numConnections/2-1 {
            client[c].pppg++ <--> Access { delay = 12.5ms; } <--> left[0].pppg++;
            client[c].pppg++ <--> Access { delay = 12.5ms; } <--> left[1].pppg++;
            blueXExit.pppg++ <--> Access { delay = 12.5ms; } <--> server[c].pppg++;
            blueTExit.pppg++ <--> Access { delay = 12.5ms; } <--> server[c].pppg++;
        }
        for c=numConnections/2..numConnections-1 {
            client[c].pppg++ <--> Access { delay = 15ms; } <--> left[1].pppg++;
            client[c].pppg++ <--> Access { delay = 5ms; } <--> left[0].pppg++;
            redTExit.pppg++ <--> Access { delay = 10ms; } <--> server[c].pppg++;
            redXExit.pppg++ <--> Access { delay = 10ms; } <--> server[c].pppg++;
        }
}

package mporbexperiments.evaluation;

import mptcp.transportlayer.tcp.MpTcp;

simple EvaluationSatcp extends MpTcp
{
    parameters:
        @class("inet::tcp::MpTcp");
        // SaTCP's single-path scenario-mode defaults.
        xml scenario;
        double handoverFreezeDuration @unit(s) = default(1.3s);
        double handoverReportLeadTime @unit(s) = default(0.5s);
        bool useLeosatellitesHandoverOracle = default(false);
        string leosatellitesHandoverOracleModule = default("^.^.handoverOracle"); // Used by the LEO link sharing simulation
}

package mporbexperiments.workload;

import inet.applications.contract.IApp;

simple WorkloadEndpoint like IApp
{
    parameters:
        @class(mporbexperiments::WorkloadEndpoint);
        string workloadFile;
        string metricsModule = default("^.^.workloadMetrics");
        int activePortBase = default(33000);
        int passivePortBase = default(1000);
        int portStride = default(6);
        // With port reuse, the schedule gives no slots. The receiver takes the lowest slot free at both
        // endpoints when each flow starts, and each endpoint frees it portReuseDelay after its socket closes.
        // The delay must cover TCP TIME_WAIT (2 * msl).
        bool reusePorts = default(false);
        int portSlots = default(0);
        double portReuseDelay @unit(s) = default(60s);
        bool fullMssPadding = default(false);
    gates:
        input socketIn;
        output socketOut;
}

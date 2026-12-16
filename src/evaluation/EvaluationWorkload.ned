package mporbexperiments.evaluation;

import inet.applications.contract.IApp;

simple EvaluationWorkloadEndpoint like IApp
{
    parameters:
        @class(mporbexperiments::WorkloadEndpoint);
        string workloadFile;
        string metricsModule = default("^.^.workloadMetrics");
        string senderModule = default("client");
        string receiverModule = default("server");
        int activePortBase = default(1024);
        int passivePortBase = default(1024);
        int portStride = default(6);
        bool fullMssPadding = default(false);
    gates:
        input socketIn;
        output socketOut;
}

simple EvaluationWorkloadMetrics
{
    parameters:
        @class(mporbexperiments::EvaluationWorkloadMetrics);
        int portBase = default(1024);
        int portStride = default(6);
        double arrivalCutoff @unit(s) = default(-1s);
        double drainIdleTimeout @unit(s) = default(600s);
        string flowFile;
        string binFile;
}

network EvaluationWorkloadDumbbell extends EvaluationDumbbell
{
    submodules:
        workloadMetrics: EvaluationWorkloadMetrics;
}

simple EvaluationWorkloadDiagnostics
{
    parameters:
        @class(mporbexperiments::EvaluationWorkloadDiagnostics);
        string outputDirectory;
        bool omega;
        double captureStart @unit(s) = default(235s);
        double captureEnd @unit(s) = default(295s);
        bool recordHandshake = default(true);
        bool recordAllPairs = default(false);
        string expectedSchedulerMode = default("");
}

network EvaluationWorkloadHandshake extends EvaluationWorkloadDumbbell
{
    submodules:
        diagnosticRecorder: EvaluationWorkloadDiagnostics;
}

network EvaluationWorkloadPareto extends EvaluationPareto
{
    submodules:
        workloadMetrics: EvaluationWorkloadMetrics;
}

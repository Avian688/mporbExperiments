package mporbexperiments.evaluation;

simple EvaluationRecorder
{
    parameters:
        bool enabled = default(true);
        int numConnections;
        int firstConnectionRanks = default(0);
        bool recordPathMetrics = default(false);
        bool recordCoreLinks = default(false);
        bool recordAccessLinks = default(false);
        bool recordMechanismA = default(false);
        bool recordMechanismB = default(false);
        bool recordWindowUpdates = default(false);
        int passivePort = default(1000);
        double interval @unit(s) = default(100ms);
        string outputFile;
        @class(mporbexperiments::EvaluationRecorder);
}

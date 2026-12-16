#ifndef MPORBEXPERIMENTS_WORKLOAD_OBSERVER_H
#define MPORBEXPERIMENTS_WORKLOAD_OBSERVER_H

#include <cstdint>
#include <omnetpp.h>

namespace mporbexperiments {

class WorkloadEndpoint;

class WorkloadObserver
{
  public:
    virtual ~WorkloadObserver() = default;
    virtual void registerFlow(int id, int64_t expectedBytes, omnetpp::simtime_t arrival, int sender,
                              int receiver, int passivePort, int portStride) = 0;
    virtual void connectionEstablished(int id) = 0;
    virtual void receiveBytes(int id, int64_t bytes) = 0;
    virtual void socketFailed(int id) = 0;
    virtual void socketOpened(int, WorkloadEndpoint *, int, bool) {}
    virtual void watchDiagnosticConnection(int, omnetpp::cModule *, int, bool) {}
};

} // namespace mporbexperiments

#endif

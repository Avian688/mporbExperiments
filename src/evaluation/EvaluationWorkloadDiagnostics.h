// SPDX-License-Identifier: LGPL-3.0-or-later
#ifndef MPORBEXPERIMENTS_EVALUATION_WORKLOAD_DIAGNOSTICS_H
#define MPORBEXPERIMENTS_EVALUATION_WORKLOAD_DIAGNOSTICS_H

#include <memory>
#include <omnetpp.h>

namespace mporbexperiments {

class EvaluationWorkloadDiagnostics : public omnetpp::cSimpleModule, public omnetpp::cListener
{
  private:
    struct Capture;
    std::unique_ptr<Capture> capture;
    omnetpp::cMessage *tick = nullptr;

  public:
    EvaluationWorkloadDiagnostics();
    ~EvaluationWorkloadDiagnostics() override;
    void registerFlow(int id, int pair, omnetpp::simtime_t arrival, int basePort, int stride);
    void receiveBytes(int id, int64_t bytes);

  protected:
    void initialize() override;
    void handleMessage(omnetpp::cMessage *message) override;
    void finish() override;
    using cListener::receiveSignal;
    void receiveSignal(omnetpp::cComponent *, omnetpp::simsignal_t, const char *, omnetpp::cObject *) override;
    void receiveSignal(omnetpp::cComponent *, omnetpp::simsignal_t, omnetpp::intval_t, omnetpp::cObject *) override;
    void receiveSignal(omnetpp::cComponent *, omnetpp::simsignal_t, omnetpp::cObject *, omnetpp::cObject *) override;
};

} // namespace mporbexperiments
#endif

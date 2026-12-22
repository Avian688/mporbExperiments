#ifndef MPORBEXPERIMENTS_WORKLOAD_WORKLOADENDPOINT_H
#define MPORBEXPERIMENTS_WORKLOAD_WORKLOADENDPOINT_H

#include <cstdint>
#include <memory>
#include <string>
#include <unordered_map>
#include <vector>

#include "inet/transportlayer/contract/tcp/TcpSocket.h"

namespace mporbexperiments {

class WorkloadObserver;

class WorkloadEndpoint : public omnetpp::cSimpleModule, public inet::TcpSocket::ICallback
{
  private:
    struct Transfer {
        omnetpp::simtime_t at;
        int id;
        int slot;
        std::int64_t bytes;
        int server;
        int client;
        bool sending;
    };

    struct Session {
        std::unique_ptr<inet::TcpSocket> socket;
        int flowId;
        std::int64_t bytes;
        std::int64_t received = 0;
        bool sending;
        int slot = -1;
        bool payloadSent = false;
        bool closeRequested = false;
        bool finished = false;
    };

    WorkloadObserver *metrics = nullptr;
    std::string senderModule = "userTerminal";
    std::string receiverModule = "userTerminal";
    omnetpp::cMessage *dispatch = nullptr;
    int activePortBase = 0;
    int passivePortBase = 0;
    int portStride = 0;
    int paddingMss = 0;
    bool reusePorts = false;
    omnetpp::simtime_t portReuseDelay;
    // With port reuse: when each slot may be bound again at this terminal, and the slots receivers chose for
    // the flows this terminal sends.
    std::vector<omnetpp::simtime_t> slotFreeAt;
    std::unordered_map<int, int> reservedSlots;
    std::unordered_map<int, WorkloadEndpoint *> senders;
    std::vector<Transfer> transfers;
    std::unordered_map<int, Session> sessions;

    static bool laterTransfer(const Transfer& a, const Transfer& b);
    void readWorkload(const char *path);
    bool open(const Transfer& transfer);
    void close(Session& session);
    WorkloadEndpoint *senderEndpoint(int server);
    int reserveSlot(const Transfer& transfer);
    void releaseSlot(Session& session);

  protected:
    int numInitStages() const override;
    void initialize(int stage) override;
    void handleMessage(omnetpp::cMessage *msg) override;

    void socketDataArrived(inet::TcpSocket *socket, inet::Packet *packet, bool urgent) override;
    void socketAvailable(inet::TcpSocket *socket, inet::TcpAvailableInfo *availableInfo) override;
    void socketEstablished(inet::TcpSocket *socket) override;
    void socketPeerClosed(inet::TcpSocket *socket) override;
    void socketClosed(inet::TcpSocket *socket) override;
    void socketFailure(inet::TcpSocket *socket, int code) override;
    void socketStatusArrived(inet::TcpSocket *socket, inet::TcpStatusInfo *status) override;
    void socketDeleted(inet::TcpSocket *socket) override {}

  public:
    const char *socketState(int socketId) const;
    void cancelSession(int socketId);
    ~WorkloadEndpoint() override;
};

} // namespace mporbexperiments

#endif

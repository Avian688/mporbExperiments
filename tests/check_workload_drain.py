#!/usr/bin/env python3
"""Compile the production lifecycle branches against small test doubles, without opp_run."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

root = Path(__file__).resolve().parents[1]
tcp = (root.parent / 'mptcp/src/transportlayer/tcp/MpTcpConnection.cc').read_text()
app = (root / 'src/workload/WorkloadEndpoint.cc').read_text()
metrics = (root / 'src/evaluation/EvaluationWorkloadMetrics.cc').read_text()


def section(text, start, stop):
    pos = text.index(start)
    return text[pos:text.index(stop, pos)]


master = section(tcp, '    const bool master = subflowConn', '    if (subflowConn != nullptr && subflowConn->getIsMaster()')
callbacks = section(app, 'void WorkloadEndpoint::socketPeerClosed', 'void WorkloadEndpoint::socketStatusArrived')
terminal = section(metrics, '    void progress(Flow&', '    using Timers')
watchdog = section(metrics, '    void handleMessage(cMessage', '    void socketOpened').replace(' override', '')

code = r'''
#include <cassert>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <stdexcept>
#include <algorithm>
enum { TCP_S_SYN_RCVD, TCP_S_LISTEN, TCP_S_CLOSED, TCP_S_SYN_SENT, TCP_E_TIMEOUT_CONN_ESTAB,
       TCP_E_ABORT, TCP_E_RCV_RST, TCP_E_RCV_UNEXP_SYN, TCP_I_TIMED_OUT, TCP_I_CONNECTION_RESET };
struct Master {
    bool isMaster=true, independent=true, fork=false, removed=false, prepared=false;
    int indication=-1;
    bool getIsMaster() {return isMaster;}
    Master& par(const char*) {return *this;}
    bool boolValue() {return independent;}
    void removeSubflow(Master*) {removed=true;}
    void sendIndicationToApp(int code) {assert(indication==-1); indication=code;}
    void performStateTransition(int event) {assert(event==TCP_E_ABORT);}
    void scheduleMetaRemoval() {removed=true;}
    void prepareForRemoval() {prepared=true;}
    void change(int oldState,int newState,int event) {
        auto *subflowConn=this, *state=this, *tcpMain=this;
''' + master + r'''
    }
};
#define Enter_Method_Silent()
#define cRuntimeError(msg, ...) std::runtime_error(msg)
using cMessage=int;
struct SimTime {
    static int fromRaw(int t) {return t;}
    SimTime(int t,int): t(t) {}
    operator int() const {return t;}
    int t;
};
constexpr int SIMTIME_S=1;
struct Flow {
    int lastProgress=-1, failure=-1, completion=-1;
    bool done() const {return failure>=0 || completion>=0;}
};
struct Metrics {
    int now=300, lastProgress=0, outstanding=1, deadline=-1;
    bool arrivalsClosed=false;
    Flow flow;
    cMessage timer, *drainTimer=&timer;
    struct Timeout {
        operator int() const {return 600;}
        std::string str() const {return "600";}
    } idleTimeout;
    int simTime() {return now;}
    void scheduleAt(int t,cMessage*) {deadline=t;}
    void rescheduleAt(int t,cMessage*) {deadline=t;}
    void inspectOutstanding(std::ostream *out=nullptr) {if(out) *out<<"flow=15856";}
    Metrics& par(const char*) {return *this;}
    std::string stdstringValue() const {return "test";}
    void endSimulation() {throw 1;}
    void socketFailed(int) {terminal(flow,true);}
''' + terminal + watchdog + r'''
};
struct TcpSocket {int getSocketId() {return 0;}};
struct WorkloadEndpoint {
    struct Session {bool sending=false, payloadSent=false, finished=false; int received=0, bytes=10000, flowId=0;};
    std::map<int,Session> sessions{{0,{}}};
    Metrics *metrics;
    bool closed=false;
    void close(Session&) {closed=true;}
    void socketPeerClosed(TcpSocket*);
    void socketClosed(TcpSocket*);
    void socketFailure(TcpSocket*,int);
};
''' + callbacks + r'''
int main() {
    for(int event : {TCP_E_TIMEOUT_CONN_ESTAB, TCP_E_ABORT, TCP_E_RCV_RST}) {
        Master m;
        m.change(TCP_S_SYN_SENT,TCP_S_CLOSED,event);
        assert(m.prepared && m.removed);
        assert(m.indication==(event==TCP_E_RCV_RST ? TCP_I_CONNECTION_RESET : TCP_I_TIMED_OUT));
        Master sibling; sibling.isMaster=false;
        sibling.change(TCP_S_SYN_SENT,TCP_S_CLOSED,event);
        assert(!sibling.prepared && sibling.indication==-1);
    }
    Master halfOpen;
    halfOpen.change(TCP_S_SYN_RCVD,TCP_S_LISTEN,TCP_E_TIMEOUT_CONN_ESTAB);
    assert(halfOpen.prepared && halfOpen.indication==TCP_I_TIMED_OUT);
    Master reusable; reusable.independent=false;
    reusable.change(TCP_S_SYN_RCVD,TCP_S_LISTEN,TCP_E_TIMEOUT_CONN_ESTAB);
    assert(!reusable.prepared && reusable.indication==-1);

    TcpSocket s;
    WorkloadEndpoint a;
    Metrics m; a.metrics=&m;
    a.socketPeerClosed(&s);
    assert(!a.closed && m.outstanding==1);
    a.socketClosed(&s);
    a.socketFailure(&s,0);
    assert(m.outstanding==0 && m.flow.failure==300 && m.flow.completion==-1);
    Metrics ok; a.metrics=&ok;
    a.sessions[0]={true,true};
    a.socketClosed(&s);
    assert(ok.outstanding==1);
    ok.handleMessage(ok.drainTimer);
    for(int i=0; i<100; ++i) {
        ok.now=ok.deadline;
        if(i%10==0) ok.progress(ok.flow);
        ok.handleMessage(ok.drainTimer);
    }
    ok.terminal(ok.flow,false);
    ok.socketFailed(0);
    assert(ok.deadline==ok.now+1 && ok.outstanding==0 && ok.flow.failure==-1);
    Metrics stalled;
    try {
        while(stalled.now<=900) {
            stalled.handleMessage(stalled.drainTimer);
            stalled.now=stalled.deadline;
        }
        assert(false);
    } catch(const std::runtime_error&) {
        assert(stalled.now==900 && stalled.outstanding==1 && !stalled.flow.done());
        std::ifstream dump("test.drain.txt");
        std::string line; std::getline(dump,line); std::getline(dump,line);
        assert(line=="flow=15856");
    }
}
'''
with TemporaryDirectory() as directory:
    src = Path(directory) / 'drain.cc'
    src.write_text(code)
    exe = src.with_suffix('')
    subprocess.run([os.environ.get('CXX', 'c++'), '-std=c++17', str(src), '-o', str(exe)], check=True)
    subprocess.run([str(exe)], cwd=directory, check=True)
print('Workload lifecycle checks passed.')

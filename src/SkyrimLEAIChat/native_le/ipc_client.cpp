#include "ipc_client.h"

#include <winsock2.h>
#include <ws2tcpip.h>

#include <atomic>
#include <condition_variable>
#include <cstdlib>
#include <deque>
#include <mutex>
#include <thread>

#include "common.h"

#pragma comment(lib, "ws2_32.lib")

namespace sentai {

namespace {

struct Job {
    std::uint32_t id = 0;
    std::string payload;
    bool streaming = false;
    std::string tag;  // IpcSendLatest: a newer job with the same tag replaces this one while it waits
};

std::mutex g_lock;
std::condition_variable g_wake;
std::condition_variable g_micWake;
std::deque<Job> g_jobs;
std::deque<Job> g_micJobs;
std::deque<IpcFrame> g_frames;
std::deque<IpcFrame> g_micFrames;
std::thread g_worker;
std::thread g_micWorker;
std::atomic<bool> g_running{false};
std::atomic<std::uint32_t> g_nextId{1};
std::atomic<std::uint32_t> g_cancelledBelow{0};
std::atomic<std::uint32_t> g_micCancelledBelow{0};
std::atomic<SOCKET> g_activeSocket{INVALID_SOCKET};
std::atomic<SOCKET> g_activeMicSocket{INVALID_SOCKET};

void Push(IpcFrame frame) {
    if (frame.requestId <= g_cancelledBelow.load()) return;
    std::lock_guard<std::mutex> lk(g_lock);
    if (frame.requestId > g_cancelledBelow.load()) g_frames.push_back(std::move(frame));
}

void PushMic(IpcFrame frame) {
    if (frame.requestId <= g_micCancelledBelow.load()) return;
    std::lock_guard<std::mutex> lk(g_lock);
    if (frame.requestId > g_micCancelledBelow.load()) g_micFrames.push_back(std::move(frame));
}

SOCKET Connect() {
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return s;
    DWORD timeoutMs = 180000;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, reinterpret_cast<const char*>(&timeoutMs), sizeof(timeoutMs));
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(50007);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(s, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
        closesocket(s);
        return INVALID_SOCKET;
    }
    return s;
}

bool SendAll(SOCKET s, const std::string& data) {
    size_t sent = 0;
    while (sent < data.size()) {
        int n = send(s, data.data() + sent, static_cast<int>(data.size() - sent), 0);
        if (n <= 0) return false;
        sent += static_cast<size_t>(n);
    }
    return true;
}

bool RecvFrame(SOCKET s, std::string& carry, std::string& frame) {
    char buf[8192];
    for (;;) {
        size_t nl = carry.find('\n');
        if (nl != std::string::npos) {
            size_t length = static_cast<size_t>(std::strtoul(carry.substr(0, nl).c_str(), nullptr, 10));
            if (carry.size() - nl - 1 >= length) {
                frame = carry.substr(nl + 1, length);
                carry.erase(0, nl + 1 + length);
                return true;
            }
        }
        int n = recv(s, buf, sizeof(buf), 0);
        if (n <= 0) return false;
        carry.append(buf, static_cast<size_t>(n));
    }
}

void RunJob(const Job& job) {
    SOCKET s = Connect();
    if (s == INVALID_SOCKET) {
        if (job.streaming) Push({job.id, "", "The AI is not running (no answer on 127.0.0.1:50007).", true});
        Log("IPC connect failed for request %u", job.id);
        return;
    }
    std::string framed = std::to_string(job.payload.size()) + "\n" + job.payload;
    if (!SendAll(s, framed)) {
        closesocket(s);
        if (job.streaming) Push({job.id, "", "Sending to the AI failed.", true});
        return;
    }
    if (!job.streaming) {
        closesocket(s);
        return;
    }
    {
        std::lock_guard<std::mutex> lk(g_lock);
        if (!g_running || job.id <= g_cancelledBelow.load()) {
            closesocket(s);
            return;
        }
        g_activeSocket = s;
    }
    std::string carry, frame;
    bool gotFinal = false;
    while (g_running && RecvFrame(s, carry, frame)) {
        bool final = frame.find("\"done\": true") != std::string::npos || frame.find("\"done\":true") != std::string::npos ||
                     frame.find("\"done\"") == std::string::npos;
        Push({job.id, frame, "", final});
        if (final) {
            gotFinal = true;
            break;
        }
    }
    {
        std::lock_guard<std::mutex> lk(g_lock);
        g_activeSocket = INVALID_SOCKET;
        closesocket(s);
    }
    if (!gotFinal) Push({job.id, "", job.id <= g_cancelledBelow.load() ? "" : "The AI connection closed before the reply finished.", true});
}

void RunMicJob(const Job& job) {
    SOCKET s = Connect();
    if (s == INVALID_SOCKET) {
        PushMic({job.id, "", "The AI is not running (no answer on 127.0.0.1:50007).", true});
        Log("IPC mic connect failed for request %u", job.id);
        return;
    }
    std::string framed = std::to_string(job.payload.size()) + "\n" + job.payload;
    if (!SendAll(s, framed)) {
        closesocket(s);
        PushMic({job.id, "", "Sending to the AI failed.", true});
        return;
    }
    {
        std::lock_guard<std::mutex> lk(g_lock);
        if (!g_running || job.id <= g_micCancelledBelow.load()) {
            closesocket(s);
            return;
        }
        g_activeMicSocket = s;
    }
    std::string carry, frame;
    bool gotFinal = false;
    while (g_running && RecvFrame(s, carry, frame)) {
        bool final = frame.find("\"done\": true") != std::string::npos || frame.find("\"done\":true") != std::string::npos ||
                     frame.find("\"done\"") == std::string::npos;
        PushMic({job.id, frame, "", final});
        if (final) {
            gotFinal = true;
            break;
        }
    }
    {
        std::lock_guard<std::mutex> lk(g_lock);
        g_activeMicSocket = INVALID_SOCKET;
        closesocket(s);
    }
    if (!gotFinal) PushMic({job.id, "", job.id <= g_micCancelledBelow.load() ? "" : "The AI connection closed before the reply finished.", true});
}

void MicWorkerMain() {
    while (g_running) {
        Job job;
        {
            std::unique_lock<std::mutex> lk(g_lock);
            g_micWake.wait(lk, [] { return !g_micJobs.empty() || !g_running; });
            if (!g_running) break;
            job = std::move(g_micJobs.front());
            g_micJobs.pop_front();
        }
        if (job.id <= g_micCancelledBelow.load()) continue;
        RunMicJob(job);
    }
}

void WorkerMain() {
    while (g_running) {
        Job job;
        {
            std::unique_lock<std::mutex> lk(g_lock);
            g_wake.wait(lk, [] { return !g_jobs.empty() || !g_running; });
            if (!g_running) break;
            job = std::move(g_jobs.front());
            g_jobs.pop_front();
        }
        if (job.streaming && job.id <= g_cancelledBelow.load()) continue;
        RunJob(job);
    }
}

}  // namespace

void IpcStart() {
    if (g_running.exchange(true)) return;
    WSADATA wsa{};
    WSAStartup(MAKEWORD(2, 2), &wsa);
    g_worker = std::thread(WorkerMain);
    g_micWorker = std::thread(MicWorkerMain);
}

void IpcStop() {
    if (!g_running.exchange(false)) return;
    g_wake.notify_all();
    g_micWake.notify_all();
    {
        // Only the worker closes the handle. Wake its blocked receive without racing reuse.
        std::lock_guard<std::mutex> lk(g_lock);
        const SOCKET active = g_activeSocket.load();
        if (active != INVALID_SOCKET) shutdown(active, SD_BOTH);
        const SOCKET activeMic = g_activeMicSocket.load();
        if (activeMic != INVALID_SOCKET) shutdown(activeMic, SD_BOTH);
    }
    if (g_worker.joinable()) g_worker.join();
    if (g_micWorker.joinable()) g_micWorker.join();
    WSACleanup();
}

std::uint32_t IpcMicRequest(const std::string& payload) {
    std::uint32_t id = g_nextId++;
    {
        std::lock_guard<std::mutex> lk(g_lock);
        g_micJobs.push_back({id, payload, true});
    }
    g_micWake.notify_one();
    return id;
}

void IpcMicCancel() {
    g_micCancelledBelow = g_nextId.load() - 1;
    {
        std::lock_guard<std::mutex> lk(g_lock);
        const SOCKET activeMic = g_activeMicSocket.load();
        if (activeMic != INVALID_SOCKET) shutdown(activeMic, SD_BOTH);
        g_micFrames.clear();
    }
}

bool IpcMicPoll(IpcFrame& out) {
    std::lock_guard<std::mutex> lk(g_lock);
    if (g_micFrames.empty()) return false;
    out = std::move(g_micFrames.front());
    g_micFrames.pop_front();
    return true;
}

std::uint32_t IpcRequest(const std::string& payload) {
    std::uint32_t id = g_nextId++;
    {
        std::lock_guard<std::mutex> lk(g_lock);
        g_jobs.push_back({id, payload, true});
    }
    g_wake.notify_one();
    return id;
}

void IpcSend(const std::string& payload) {
    {
        std::lock_guard<std::mutex> lk(g_lock);
        g_jobs.push_back({0, payload, false});
    }
    g_wake.notify_one();
}

void IpcSendLatest(const std::string& tag, const std::string& payload) {
    {
        std::lock_guard<std::mutex> lk(g_lock);
        for (Job& j : g_jobs) {
            if (!j.streaming && j.tag == tag) {
                j.payload = payload;
                return;
            }
        }
        g_jobs.push_back({0, payload, false, tag});
    }
    g_wake.notify_one();
}

void IpcCancel() {
    g_cancelledBelow = g_nextId.load() - 1;
    {
        // Only the worker closes the handle. Wake its blocked receive without racing reuse.
        std::lock_guard<std::mutex> lk(g_lock);
        const SOCKET active = g_activeSocket.load();
        if (active != INVALID_SOCKET) shutdown(active, SD_BOTH);
    }
    std::lock_guard<std::mutex> lk(g_lock);
    g_frames.clear();
}

bool IpcPoll(IpcFrame& out) {
    std::lock_guard<std::mutex> lk(g_lock);
    if (g_frames.empty()) return false;
    out = std::move(g_frames.front());
    g_frames.pop_front();
    return true;
}

}  // namespace sentai

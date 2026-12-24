#pragma once
// Asynchronous length-prefixed TCP client for the local Sentient Python daemon (127.0.0.1:50007).

#include <cstdint>
#include <string>

namespace sentai {

struct IpcFrame {
    std::uint32_t requestId = 0;
    std::string json;
    std::string error;
    bool last = false;
};

void IpcStart();
void IpcStop();
std::uint32_t IpcRequest(const std::string& payload);
std::uint32_t IpcMicRequest(const std::string& payload);
void IpcSend(const std::string& payload);
void IpcSendLatest(const std::string& tag, const std::string& payload);  // replaces a waiting job with the same tag
void IpcCancel();
void IpcMicCancel();
bool IpcPoll(IpcFrame& out);
bool IpcMicPoll(IpcFrame& out);

}  // namespace sentai

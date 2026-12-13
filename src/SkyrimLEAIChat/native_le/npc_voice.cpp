#include "npc_voice.h"

#include <atomic>
#include <cctype>
#include <condition_variable>
#include <cstdio>
#include <deque>
#include <fstream>
#include <map>
#include <mutex>
#include <sstream>
#include <thread>
#include <vector>

#include "common.h"
#include "game_state.h"
#include "json_lite.h"

namespace sentai {

namespace {

constexpr std::uint32_t kSlotCount = 16;
constexpr std::uint32_t kLocalInfoBase = 0x000810;

struct Job {
    std::uint32_t ticket = 0;
    std::uint32_t slot = 0;
    std::string srcBase;
    std::string destDir;
    std::uint32_t modIndex = 0;
};

std::map<std::string, std::string> g_voiceTypeEdid;
std::map<std::string, std::string> g_voiceTypeByLocalOffset;
float* g_slotGlobal = nullptr;
std::uint32_t g_espModIndex = 0;
std::uint32_t g_topicFormId = 0;
bool g_checked = false;
std::uint32_t g_nextTicket = 1;
std::uint32_t g_slotCursor = 0;
ULONGLONG g_slotBusyUntilTick[kSlotCount] = {};

std::mutex g_lock;
std::condition_variable g_wake;
std::deque<Job> g_jobs;
std::map<std::uint32_t, SlotState> g_states;
std::map<std::uint32_t, double> g_ticketSeconds;
std::map<std::uint32_t, std::uint32_t> g_ticketSlot;
std::map<std::uint32_t, Job> g_ticketJobs;
std::thread g_worker;
std::atomic<bool> g_running{false};
std::string g_lastError;  // main thread only (Prepare/Speak run from the frame task)

bool CopyOne(const std::string& from, const std::string& to) {
    if (CopyFileA(from.c_str(), to.c_str(), FALSE) != 0) return true;
    const DWORD error = GetLastError();
    Log("NPC voice: copy failed err=%lu from=%s to=%s", static_cast<unsigned long>(error), from.c_str(), to.c_str());
    return false;
}

bool ReadVoicePairSizes(const std::string& base, std::uint64_t& wavBytes, std::uint64_t& lipBytes) {
    WIN32_FILE_ATTRIBUTE_DATA wav{}, lip{};
    if (!GetFileAttributesExA((base + ".wav").c_str(), GetFileExInfoStandard, &wav) ||
        !GetFileAttributesExA((base + ".lip").c_str(), GetFileExInfoStandard, &lip))
        return false;

    ULARGE_INTEGER wavSize{};
    wavSize.LowPart = wav.nFileSizeLow;
    wavSize.HighPart = wav.nFileSizeHigh;
    ULARGE_INTEGER lipSize{};
    lipSize.LowPart = lip.nFileSizeLow;
    lipSize.HighPart = lip.nFileSizeHigh;
    wavBytes = wavSize.QuadPart;
    lipBytes = lipSize.QuadPart;
    return wavBytes > 44 && lipBytes >= 28;
}

std::uint64_t FileBytes(const std::string& path) {
    WIN32_FILE_ATTRIBUTE_DATA data{};
    if (!GetFileAttributesExA(path.c_str(), GetFileExInfoStandard, &data)) return 0;
    ULARGE_INTEGER size{};
    size.LowPart = data.nFileSizeLow;
    size.HighPart = data.nFileSizeHigh;
    return size.QuadPart;
}

bool FileMatches(const std::string& path, std::uint64_t expectedBytes) {
    return expectedBytes > 0 && FileBytes(path) == expectedBytes;
}

double ReadWavDurationSeconds(const std::string& wavPath) {
    std::ifstream in(wavPath, std::ios::binary);
    if (!in) return 0.0;
    unsigned char hdr[128]{};
    in.read(reinterpret_cast<char*>(hdr), sizeof(hdr));
    const auto got = static_cast<std::size_t>(in.gcount());
    if (got < 44 || std::memcmp(hdr, "RIFF", 4) != 0 || std::memcmp(hdr + 8, "WAVE", 4) != 0) return 0.0;
    std::uint32_t byteRate = 0;
    std::uint32_t dataBytes = 0;
    std::size_t pos = 12;
    while (pos + 8 <= got) {
        std::uint32_t chunkSize = 0;
        std::memcpy(&chunkSize, hdr + pos + 4, 4);
        if (std::memcmp(hdr + pos, "fmt ", 4) == 0 && pos + 8 + 16 <= got) {
            std::memcpy(&byteRate, hdr + pos + 8 + 8, 4);
        } else if (std::memcmp(hdr + pos, "data", 4) == 0) {
            dataBytes = chunkSize;
            break;
        }
        pos += 8 + chunkSize + (chunkSize & 1U);
    }
    if (byteRate == 0) return 0.0;
    if (dataBytes == 0) {
        const std::uint64_t total = FileBytes(wavPath);
        if (total > 44) dataBytes = static_cast<std::uint32_t>(total - 44);
    }
    return dataBytes > 0 ? static_cast<double>(dataBytes) / static_cast<double>(byteRate) : 0.0;
}

void EnsureDir(const std::string& dir) {
    std::string partial;
    std::size_t start = 0;
    if (dir.size() >= 3 && dir[1] == ':' && dir[2] == '\\') {
        partial = dir.substr(0, 3);
        start = 3;
    }
    for (std::size_t i = start; i < dir.size(); ++i) {
        const char c = dir[i];
        partial += c;
        if (c == '\\' && !CreateDirectoryA(partial.c_str(), nullptr)) {
            const DWORD error = GetLastError();
            if (error != ERROR_ALREADY_EXISTS)
                Log("NPC voice: create directory failed err=%lu path=%s", static_cast<unsigned long>(error), partial.c_str());
        }
    }
}

std::vector<std::string> SlotPrefixes() {
    if (GetEngineSpec().voiceUsesTopicPrefix) {
        return {"SentQ_SentTopic_", "SentTopic_"};
    }
    // Fallout 4 resolves <8-hex-local-info-id>_1.{wav,lip} directly.
    return {"", "SentQ_SentTopic_"};
}

void Work(const Job& job) {
    EnsureDir(job.destDir);
    char local[16], runtime[16];
    std::snprintf(local, sizeof(local), "%08X", kLocalInfoBase + job.slot);
    std::snprintf(runtime, sizeof(runtime), "%08X", (job.modIndex << 24) | (kLocalInfoBase + job.slot));

    std::uint64_t lastWavBytes = 0;
    std::uint64_t lastLipBytes = 0;
    int stablePolls = 0;
    for (int waited = 0; waited < 2000; waited += 50) {
        std::uint64_t wavBytes = 0;
        std::uint64_t lipBytes = 0;
        if (ReadVoicePairSizes(job.srcBase, wavBytes, lipBytes)) {
            if (wavBytes == lastWavBytes && lipBytes == lastLipBytes)
                ++stablePolls;
            else
                stablePolls = 1;
            lastWavBytes = wavBytes;
            lastLipBytes = lipBytes;
            if (stablePolls >= 3) {
                Log("NPC voice: source pair ready ticket=%u wav=%llu lip=%llu",
                    job.ticket,
                    static_cast<unsigned long long>(wavBytes),
                    static_cast<unsigned long long>(lipBytes));
                break;
            }
        } else {
            stablePolls = 0;
            lastWavBytes = 0;
            lastLipBytes = 0;
        }
        Sleep(50);
    }

    bool ok = true;
    bool runtimeOk = true;
    const auto prefixes = SlotPrefixes();
    for (const char* ext : {".wav", ".lip"}) {
        std::string src = job.srcBase + ext;
        if (GetFileAttributesA(src.c_str()) == INVALID_FILE_ATTRIBUTES) {
            ok = false;
            Log("NPC voice: missing %s", src.c_str());
            break;
        }
        const std::uint64_t sourceBytes = FileBytes(src);
        for (const std::string& prefix : prefixes) {
            const std::string localPath = job.destDir + prefix + local + "_1" + ext;
            const bool localCopied = CopyOne(src, localPath);
            ok = localCopied && FileMatches(localPath, sourceBytes) && ok;
            if (job.modIndex && job.modIndex < 0xFE) {
                const std::string runtimePath = job.destDir + prefix + runtime + "_1" + ext;
                const bool runtimeCopied = CopyOne(src, runtimePath);
                runtimeOk = runtimeCopied && FileMatches(runtimePath, sourceBytes) && runtimeOk;
            }
        }
    }
    const bool ready = ok && (!job.modIndex || job.modIndex >= 0xFE || runtimeOk);
    const double wavSeconds = ready ? ReadWavDurationSeconds(job.srcBase + ".wav") : 0.0;
    Log("NPC voice: copy result ticket=%u local=%d runtime=%d ready=%d dur=%.2fs",
        job.ticket, ok ? 1 : 0, runtimeOk ? 1 : 0, ready ? 1 : 0, wavSeconds);
    std::lock_guard<std::mutex> lk(g_lock);
    g_states[job.ticket] = ready ? SlotState::Ready : SlotState::Failed;
    if (wavSeconds > 0.0) {
        g_ticketSeconds[job.ticket] = wavSeconds;
        g_slotBusyUntilTick[job.slot] = GetTickCount64() + static_cast<ULONGLONG>(wavSeconds * 1000.0) + 2500ULL;
    } else if (!ready) {
        g_slotBusyUntilTick[job.slot] = 0;
    }
}

void WorkerMain() {
    while (g_running) {
        Job job;
        {
            std::unique_lock<std::mutex> lk(g_lock);
            g_wake.wait(lk, [] { return !g_jobs.empty() || !g_running; });
            if (!g_running) break;
            job = g_jobs.front();
            g_jobs.pop_front();
        }
        try {
            Work(job);
        } catch (...) {
            std::lock_guard<std::mutex> lk(g_lock);
            g_states[job.ticket] = SlotState::Failed;
        }
    }
}

void LoadVoiceTypes() {
    std::ifstream in(GameRoot() + "sentient_data\\esm_voice_types.json");
    if (!in) return;
    std::stringstream ss;
    ss << in.rdbuf();
    JsonValue v;
    if (!ParseJson(ss.str(), v)) return;
    std::map<std::string, int> localCounts;
    for (const auto& kv : v.fields) {
        std::string key = kv.first;
        for (char& c : key) c = static_cast<char>(toupper(static_cast<unsigned char>(c)));
        std::string edid = kv.second.Str();
        g_voiceTypeEdid[key] = edid;
        if (key.size() == 8) {
            std::string local = "00" + key.substr(2);
            ++localCounts[local];
            if (localCounts[local] == 1) g_voiceTypeByLocalOffset[local] = edid;
            else g_voiceTypeByLocalOffset.erase(local);
        }
    }
}

}  // namespace

void NpcVoiceInit() {
    LoadVoiceTypes();
    if (!g_running.exchange(true)) g_worker = std::thread(WorkerMain);
    Log("NPC voice: %u voice types loaded", static_cast<unsigned>(g_voiceTypeEdid.size()));
}

void NpcVoiceStop() {
    if (!g_running.exchange(false)) return;
    g_wake.notify_all();
    if (g_worker.joinable()) g_worker.join();
}

bool NpcVoiceAvailable() {
    if (!g_slotGlobal) {
        g_slotGlobal = FindSentientGlobal(&g_espModIndex, &g_topicFormId);
        if (g_slotGlobal && g_topicFormId) {
            Log("NPC voice: Sentient.esp active at mod index %02X (topic %08X); 3D NPC voice + lip sync enabled",
                g_espModIndex, g_topicFormId);
        } else if (!g_checked) {
            Log("NPC voice: Sentient.esp not yet resolved; falling back to direct WAV playback until loaded");
        }
        g_checked = true;
    }
    return g_slotGlobal != nullptr && g_topicFormId != 0;
}

std::string NpcVoiceLastError() { return g_lastError.empty() ? "unknown voice error" : g_lastError; }

std::uint32_t NpcVoicePrepare(const std::string& audioFileRel, std::uint32_t voiceTypeId) {
    if (audioFileRel.empty()) {
        g_lastError = "the line has no generated audio file";
        return 0;
    }
    if (!voiceTypeId) {
        g_lastError = "the speaker has no voice type";
        return 0;
    }
    if (!NpcVoiceAvailable()) {
        g_lastError = "Sentient.esp voice slots are not loaded (SentSlot/SentTopic not found)";
        return 0;
    }
    std::string edid;
    auto it = g_voiceTypeEdid.find(FormIdHex(voiceTypeId));
    if (it != g_voiceTypeEdid.end() && !it->second.empty()) {
        edid = it->second;
    } else {
        auto itLocal = g_voiceTypeByLocalOffset.find(FormIdHex(voiceTypeId & 0x00FFFFFFU));
        if (itLocal != g_voiceTypeByLocalOffset.end()) edid = itLocal->second;
    }
    if (edid.empty()) {
        g_lastError = "voice type " + FormIdHex(voiceTypeId) + " is not listed in sentient_data\\esm_voice_types.json";
        return 0;
    }

    std::string rel = audioFileRel;
    for (char& c : rel) c = (c == '/') ? '\\' : c;
    size_t dot = rel.find_last_of('.');
    if (dot != std::string::npos) rel = rel.substr(0, dot);

    Job job;
    job.ticket = g_nextTicket++;
    {
        std::lock_guard<std::mutex> lk(g_lock);
        const ULONGLONG nowTick = GetTickCount64();
        std::uint32_t chosen = g_slotCursor % kSlotCount;
        for (std::uint32_t probe = 0; probe < kSlotCount; ++probe) {
            const std::uint32_t cand = (g_slotCursor + probe) % kSlotCount;
            if (nowTick >= g_slotBusyUntilTick[cand]) { chosen = cand; break; }
        }
        g_slotCursor = (chosen + 1) % kSlotCount;
        g_slotBusyUntilTick[chosen] = nowTick + 25000ULL;
        job.slot = chosen;
    }
    job.srcBase = GameRoot() + "Data\\" + rel;
    job.destDir = GameRoot() + "Data\\Sound\\Voice\\Sentient.esp\\" + edid + "\\";
    job.modIndex = g_espModIndex;

    {
        std::lock_guard<std::mutex> lk(g_lock);
        g_states[job.ticket] = SlotState::Pending;
        g_ticketSlot[job.ticket] = job.slot;
        g_ticketJobs[job.ticket] = job;
        g_jobs.push_back(job);
        if (g_states.size() > 256) g_states.erase(g_states.begin());
        if (g_ticketSeconds.size() > 256) g_ticketSeconds.erase(g_ticketSeconds.begin());
        if (g_ticketSlot.size() > 256) g_ticketSlot.erase(g_ticketSlot.begin());
        if (g_ticketJobs.size() > 256) g_ticketJobs.erase(g_ticketJobs.begin());
    }
    g_wake.notify_one();
    return job.ticket;
}

SlotState NpcVoiceState(std::uint32_t ticket) {
    std::lock_guard<std::mutex> lk(g_lock);
    auto it = g_states.find(ticket);
    return it == g_states.end() ? SlotState::Failed : it->second;
}

double NpcVoiceDurationSeconds(std::uint32_t ticket) {
    std::lock_guard<std::mutex> lk(g_lock);
    auto it = g_ticketSeconds.find(ticket);
    return it == g_ticketSeconds.end() ? 0.0 : it->second;
}

bool NpcVoiceSpeak(std::uint32_t ticket, std::uint32_t speakerRefId, bool toPlayer) {
    if (!NpcVoiceAvailable()) {
        g_lastError = "Sentient.esp voice slots are not loaded (SentSlot/SentTopic not found)";
        return false;
    }
    if (!speakerRefId) {
        g_lastError = "the line has no in-game speaker";
        return false;
    }
    std::uint32_t slot = 0;
    Job job;
    {
        std::lock_guard<std::mutex> lk(g_lock);
        auto it = g_ticketSlot.find(ticket);
        auto jobIt = g_ticketJobs.find(ticket);
        if (it == g_ticketSlot.end() || jobIt == g_ticketJobs.end()) {
            g_lastError = "voice slot ticket " + std::to_string(ticket) + " is no longer tracked";
            return false;
        }
        slot = it->second;
        job = jobIt->second;
    }

    char local[16];
    std::snprintf(local, sizeof(local), "%08X", kLocalInfoBase + job.slot);
    const std::string primaryPrefix = GetEngineSpec().voiceUsesTopicPrefix ? "SentQ_SentTopic_" : "";
    const std::string localWav = job.destDir + primaryPrefix + local + "_1.wav";
    const std::string localLip = job.destDir + primaryPrefix + local + "_1.lip";
    if (FileBytes(localWav) == 0 || FileBytes(localLip) == 0) {
        Log("NPC voice ERROR: verified WAV/LIP pair missing before Say ticket=%u path=%s", ticket, localWav.c_str());
        g_lastError = "the slot WAV/LIP pair is missing: " + localWav;
        return false;
    }

    try {
        *g_slotGlobal = static_cast<float>(slot);
    } catch (...) {
        g_lastError = "writing the SentSlot global faulted";
        return false;
    }

    if (!EngineSpeakTopic(speakerRefId, g_topicFormId, toPlayer)) {
        Log("NPC voice ERROR: EngineSpeakTopic failed ticket=%u speaker=%08X topic=%08X", ticket, speakerRefId, g_topicFormId);
        g_lastError = "the engine Say call failed for speaker " + FormIdHex(speakerRefId);
        return false;
    }
    Log("NPC voice: dispatched native Say slot=%u speaker=%08X topic=%08X", slot, speakerRefId, g_topicFormId);
    return true;
}

}  // namespace sentai

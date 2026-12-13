// SkyrimLEAIChat - SKSE plugin entry for Skyrim Legendary Edition (TESV.exe 1.9.32.0).

#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>

#include "common.h"
#include "controller.h"
#include "game_state.h"
#include "ipc_client.h"
#include "npc_voice.h"

namespace {

using UInt32 = std::uint32_t;
using UInt64 = std::uint64_t;
using PluginHandle = UInt32;

constexpr PluginHandle kPluginHandle_Invalid = 0xFFFFFFFFU;
constexpr UInt32 kRuntime_1_9_32_0 = 0x09200000U;
constexpr UInt32 kRecordWorld = 'WRLD';

enum {
    kInterface_Invalid = 0,
    kInterface_Scaleform = 1,
    kInterface_Papyrus = 2,
    kInterface_Serialization = 3,
    kInterface_Task = 4,
    kInterface_Messaging = 5,
};

struct PluginInfo {
    enum { kInfoVersion = 1 };
    UInt32 infoVersion;
    const char* name;
    UInt32 version;
};

struct SKSEInterface {
    UInt32 skseVersion;
    UInt32 runtimeVersion;
    UInt32 editorVersion;
    UInt32 isEditor;
    void* (*QueryInterface)(UInt32 id);
    PluginHandle (*GetPluginHandle)(void);
    UInt32 (*GetReleaseIndex)(void);
};

struct SKSESerializationInterface {
    typedef void (*EventCallback)(SKSESerializationInterface* intfc);
    typedef void (*FormDeleteCallback)(UInt64 handle);

    UInt32 version;
    void (*SetUniqueID)(PluginHandle plugin, UInt32 uid);
    void (*SetRevertCallback)(PluginHandle plugin, EventCallback callback);
    void (*SetSaveCallback)(PluginHandle plugin, EventCallback callback);
    void (*SetLoadCallback)(PluginHandle plugin, EventCallback callback);
    void (*SetFormDeleteCallback)(PluginHandle plugin, FormDeleteCallback callback);
    bool (*WriteRecord)(UInt32 type, UInt32 version, const void* buf, UInt32 length);
    bool (*OpenRecord)(UInt32 type, UInt32 version);
    bool (*WriteRecordData)(const void* buf, UInt32 length);
    bool (*GetNextRecordInfo)(UInt32* type, UInt32* version, UInt32* length);
    UInt32 (*ReadRecordData)(void* buf, UInt32 length);
    bool (*ResolveHandle)(UInt64 handle, UInt64* handleOut);
    bool (*ResolveFormId)(UInt32 formId, UInt32* formIdOut);
};

class TaskDelegate {
public:
    virtual void Run() = 0;
    virtual void Dispose() = 0;
};

struct SKSETaskInterface {
    UInt32 interfaceVersion;
    void (*AddTask)(TaskDelegate* task);
    void (*AddUITask)(void* task);
};

struct SKSEMessagingInterface {
    struct Message {
        const char* sender;
        UInt32 type;
        UInt32 dataLen;
        void* data;
    };
    typedef void (*EventCallback)(Message* msg);

    enum {
        kMessage_PostLoad = 0,
        kMessage_PostPostLoad = 1,
        kMessage_PreLoadGame = 2,
        kMessage_PostLoadGame = 3,
        kMessage_SaveGame = 4,
        kMessage_DeleteGame = 5,
        kMessage_InputLoaded = 6,
        kMessage_NewGame = 7,
        kMessage_DataLoaded = 8,
    };

    UInt32 interfaceVersion;
    bool (*RegisterListener)(PluginHandle listener, const char* sender, EventCallback handler);
    bool (*Dispatch)(PluginHandle sender, UInt32 messageType, void* data, UInt32 dataLen, const char* receiver);
    void* (*GetEventDispatcher)(UInt32 dispatcherId);
};

std::mutex g_logLock;

// ---- Crash and swallowed-fault diagnostics -------------------------------------------------
// Written with raw Win32 calls (no mutex, no heap) so it is safe inside exception handlers and
// during process exit, when other threads may have died holding g_logLock.
char g_rawLogPath[MAX_PATH] = {};
std::atomic<DWORD> g_frameThread{0};
std::atomic<long> g_frameFaultsLogged{0};
std::atomic<long> g_workerFaultsLogged{0};
LPTOP_LEVEL_EXCEPTION_FILTER g_prevFilter = nullptr;
HMODULE g_selfModule = nullptr;

void RawLog(const char* fmt, ...) {
    if (!g_rawLogPath[0]) return;
    char msg[640];
    va_list args;
    va_start(args, fmt);
    vsnprintf(msg, sizeof(msg), fmt, args);
    va_end(args);
    SYSTEMTIME st;
    GetLocalTime(&st);
    char line[720];
    const int n = snprintf(line, sizeof(line), "%02d:%02d:%02d.%03d %s\r\n", st.wHour, st.wMinute, st.wSecond,
                           st.wMilliseconds, msg);
    if (n <= 0) return;
    HANDLE h = CreateFileA(g_rawLogPath, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_ALWAYS,
                           FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return;
    DWORD written = 0;
    WriteFile(h, line, static_cast<DWORD>((std::min)(n, static_cast<int>(sizeof(line)) - 1)), &written, nullptr);
    CloseHandle(h);
}

void DescribeAddress(const void* address, char* out, std::size_t cap) {
    HMODULE mod = nullptr;
    if (GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                           static_cast<LPCSTR>(address), &mod) && mod) {
        char path[MAX_PATH] = {};
        GetModuleFileNameA(mod, path, MAX_PATH);
        const char* base = strrchr(path, '\\');
        snprintf(out, cap, "%s+0x%X", base ? base + 1 : path,
                 static_cast<unsigned>(reinterpret_cast<std::uintptr_t>(address) - reinterpret_cast<std::uintptr_t>(mod)));
    } else {
        snprintf(out, cap, "0x%08X", static_cast<unsigned>(reinterpret_cast<std::uintptr_t>(address)));
    }
}

bool InSelf(std::uintptr_t value) {
    if (!g_selfModule) return false;
    const auto base = reinterpret_cast<std::uintptr_t>(g_selfModule);
    const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
    const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS*>(base + dos->e_lfanew);
    return value >= base && value < base + nt->OptionalHeader.SizeOfImage;
}

void LogException(const char* kind, EXCEPTION_POINTERS* ep) {
    const EXCEPTION_RECORD* er = ep->ExceptionRecord;
    char where[320];
    DescribeAddress(er->ExceptionAddress, where, sizeof(where));
    char detail[96] = "";
    if (er->ExceptionCode == EXCEPTION_ACCESS_VIOLATION && er->NumberParameters >= 2) {
        const ULONG_PTR op = er->ExceptionInformation[0];
        snprintf(detail, sizeof(detail), " (%s 0x%08X)", op == 0 ? "read" : (op == 1 ? "write" : "execute"),
                 static_cast<unsigned>(er->ExceptionInformation[1]));
    }
    // Return addresses into this DLL on the faulting stack identify which plugin call reached the fault.
    char callers[200] = "";
    std::size_t used = 0;
    __try {
        const auto* sp = reinterpret_cast<const std::uintptr_t*>(ep->ContextRecord->Esp);
        int found = 0;
        for (int k = 0; k < 256 && found < 6; ++k) {
            const std::uintptr_t v = sp[k];
            if (InSelf(v)) {
                const int w = snprintf(callers + used, sizeof(callers) - used, " +0x%X",
                                       static_cast<unsigned>(v - reinterpret_cast<std::uintptr_t>(g_selfModule)));
                if (w <= 0 || used + static_cast<std::size_t>(w) >= sizeof(callers)) break;
                used += static_cast<std::size_t>(w);
                ++found;
            }
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    RawLog("%s: code=%08X at %s%s thread=%lu pluginStack=%s", kind, static_cast<unsigned>(er->ExceptionCode), where,
           detail, static_cast<unsigned long>(GetCurrentThreadId()), used ? callers : " none");
}

bool IsFaultCode(DWORD code) {
    return code == EXCEPTION_ACCESS_VIOLATION || code == EXCEPTION_ILLEGAL_INSTRUCTION ||
           code == EXCEPTION_PRIV_INSTRUCTION || code == EXCEPTION_INT_DIVIDE_BY_ZERO ||
           code == EXCEPTION_STACK_OVERFLOW || code == EXCEPTION_DATATYPE_MISALIGNMENT ||
           code == EXCEPTION_IN_PAGE_ERROR || code == 0xE06D7363U /* C++ throw */;
}

LONG CALLBACK FaultObserver(EXCEPTION_POINTERS* ep) {
    const DWORD code = ep->ExceptionRecord->ExceptionCode;
    if (!IsFaultCode(code)) return EXCEPTION_CONTINUE_SEARCH;
    // Capture faults on engine threads too, even if another filter handles them.
    static std::atomic<unsigned> observed{0};
    if (code == EXCEPTION_ACCESS_VIOLATION && GetCurrentThreadId() != g_frameThread.load(std::memory_order_relaxed)
        && !InSelf(reinterpret_cast<std::uintptr_t>(ep->ExceptionRecord->ExceptionAddress))
        && observed.fetch_add(1) < 32) {
        LogException("Engine first-chance AV (may be handled)", ep);
    }
    if (GetCurrentThreadId() == g_frameThread.load(std::memory_order_relaxed)) {
        if (g_frameFaultsLogged.fetch_add(1) < 60) LogException("Fault inside plugin frame", ep);
    } else if (code != 0xE06D7363U && InSelf(reinterpret_cast<std::uintptr_t>(ep->ExceptionRecord->ExceptionAddress))) {
        if (g_workerFaultsLogged.fetch_add(1) < 20) LogException("Fault in plugin worker thread", ep);
    }
    return EXCEPTION_CONTINUE_SEARCH;  // observe only; existing handlers decide what happens
}

LONG WINAPI CrashFilter(EXCEPTION_POINTERS* ep) {
    LogException("UNHANDLED EXCEPTION - game is crashing", ep);
    return g_prevFilter ? g_prevFilter(ep) : EXCEPTION_CONTINUE_SEARCH;
}

void InstallCrashDiagnostics() {
    const std::string path = sentai::GameRoot() + sentai::GetEngineSpec().logFileName;
    strncpy_s(g_rawLogPath, path.c_str(), _TRUNCATE);
    GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       reinterpret_cast<LPCSTR>(&InstallCrashDiagnostics), &g_selfModule);
    AddVectoredExceptionHandler(0, FaultObserver);
    g_prevFilter = SetUnhandledExceptionFilter(CrashFilter);
    RawLog("Crash diagnostics installed (fault observer + unhandled-exception logger)");
}

PluginHandle g_handle = kPluginHandle_Invalid;
SKSESerializationInterface* g_serial = nullptr;
SKSETaskInterface* g_task = nullptr;
SKSEMessagingInterface* g_msg = nullptr;

std::atomic<bool> g_tickerRunning{false};
std::atomic<bool> g_frameQueued{false};
std::atomic<bool> g_dataLoaded{false};
std::mutex g_tickerMutex;
std::condition_variable g_tickerCv;
std::thread g_tickerThread;

void OnMainThreadFrame() {
    static bool initialized = false;
    if (!initialized) {
        initialized = true;
        const bool ok = sentai::EngineVerifyAddresses();
        sentai::Log("SkyrimLEAIChat first frame: address verification %s (IPC 127.0.0.1:50007)", ok ? "ok" : "WARNING mismatch");
        if (ok) {
            sentai::IpcStart();
            sentai::ControllerInit();
        }
    }
    g_frameThread.store(GetCurrentThreadId(), std::memory_order_relaxed);
    try {
        sentai::ControllerFrame();
    } catch (...) {
        sentai::Log("ControllerFrame faulted");
    }
    g_frameThread.store(0, std::memory_order_relaxed);
}

class FrameTask final : public TaskDelegate {
public:
    void Run() override {
        OnMainThreadFrame();
        g_frameQueued.store(false, std::memory_order_release);
    }
    void Dispose() override { delete this; }
};

void StartTicker() {
    if (g_tickerRunning.exchange(true)) return;
    g_tickerThread = std::thread([] {
        std::unique_lock<std::mutex> lk(g_tickerMutex);
        while (g_tickerRunning.load(std::memory_order_acquire)) {
            g_tickerCv.wait_for(lk, std::chrono::milliseconds(16), [] { return !g_tickerRunning.load(); });
            if (!g_tickerRunning.load(std::memory_order_acquire)) break;
            if (!g_dataLoaded.load(std::memory_order_acquire) || !g_task) continue;
            bool expected = false;
            if (g_frameQueued.compare_exchange_strong(expected, true, std::memory_order_acq_rel)) {
                g_task->AddTask(new FrameTask());
            }
        }
    });
}

void StopTicker() {
    if (!g_tickerRunning.exchange(false)) return;
    g_tickerCv.notify_all();
    if (g_tickerThread.joinable()) g_tickerThread.join();
}

void SaveCallback(SKSESerializationInterface* intfc) {
    std::string checkpoint = sentai::ControllerOnSave();
    if (intfc && !checkpoint.empty()) {
        intfc->WriteRecord(kRecordWorld, 1, checkpoint.data(), static_cast<UInt32>(checkpoint.size()));
    }
}

void LoadCallback(SKSESerializationInterface* intfc) {
    std::string checkpoint;
    UInt32 type = 0, version = 0, length = 0;
    while (intfc && intfc->GetNextRecordInfo(&type, &version, &length)) {
        if (type == kRecordWorld && length > 0 && length < 512) {
            std::string buf(length, '\0');
            intfc->ReadRecordData(&buf[0], length);
            checkpoint = buf;
        }
    }
    sentai::ControllerOnLoad(checkpoint);
}

void RevertCallback(SKSESerializationInterface*) {
    sentai::ControllerOnNewGame();
}

void OnSkseMessage(SKSEMessagingInterface::Message* msg) {
    if (!msg) return;
    if (msg->type == SKSEMessagingInterface::kMessage_DataLoaded) {
        sentai::Log("SKSE DataLoaded: starting 60 Hz main-thread task ticker");
        g_dataLoaded.store(true, std::memory_order_release);
        StartTicker();
    } else if (msg->type == SKSEMessagingInterface::kMessage_NewGame) {
        sentai::ControllerOnNewGame();
    }
}

}  // namespace

namespace sentai {

const EngineSpec& GetEngineSpec() {
    static const EngineSpec kSpec{
        "skse",
        "SKSE",
        "SkyrimLEAIChat.log",
        true,
        true,
        "septims",
        "Gold",
        "Skyrim",
        "Prisoner",
        "Adventurer",
        "Journal updated: ",
    };
    return kSpec;
}

void Log(const char* fmt, ...) {
    char msg[1024];
    va_list args;
    va_start(args, fmt);
    vsnprintf(msg, sizeof(msg), fmt, args);
    va_end(args);
    std::lock_guard<std::mutex> lk(g_logLock);
    std::string path = GameRoot() + GetEngineSpec().logFileName;
    FILE* f = nullptr;
    if (fopen_s(&f, path.c_str(), "a") == 0 && f) {
        SYSTEMTIME st;
        GetLocalTime(&st);
        fprintf(f, "%02d:%02d:%02d.%03d %s\n", st.wHour, st.wMinute, st.wSecond, st.wMilliseconds, msg);
        fclose(f);
    }
}

std::string GameRoot() {
    static std::string root;
    if (root.empty()) {
        char path[MAX_PATH] = {};
        GetModuleFileNameA(nullptr, path, MAX_PATH);
        std::string p = path;
        root = p.substr(0, p.find_last_of("\\/") + 1);
    }
    return root;
}

std::uint64_t NowMs() {
    return static_cast<std::uint64_t>(GetTickCount64());
}

}  // namespace sentai

extern "C" {

__declspec(dllexport) bool SKSEPlugin_Query(const SKSEInterface* skse, PluginInfo* info) {
    info->infoVersion = PluginInfo::kInfoVersion;
    info->name = "SkyrimLEAIChat";
    info->version = 1;
    if (!skse || skse->isEditor != 0) return false;
    if (skse->runtimeVersion != kRuntime_1_9_32_0) {
        sentai::Log("Refusing load: runtime %08X != TESV 1.9.32.0 (%08X)", skse->runtimeVersion, kRuntime_1_9_32_0);
        return false;
    }
    return true;
}

__declspec(dllexport) bool SKSEPlugin_Load(const SKSEInterface* skse) {
    sentai::Log("SkyrimLEAIChat loading (SKSE %08X, runtime %08X)", skse->skseVersion, skse->runtimeVersion);
    InstallCrashDiagnostics();
    g_handle = skse->GetPluginHandle();
    g_serial = static_cast<SKSESerializationInterface*>(skse->QueryInterface(kInterface_Serialization));
    if (g_serial) {
        g_serial->SetUniqueID(g_handle, 'SNTL');
        g_serial->SetRevertCallback(g_handle, RevertCallback);
        g_serial->SetSaveCallback(g_handle, SaveCallback);
        g_serial->SetLoadCallback(g_handle, LoadCallback);
    }
    g_task = static_cast<SKSETaskInterface*>(skse->QueryInterface(kInterface_Task));
    g_msg = static_cast<SKSEMessagingInterface*>(skse->QueryInterface(kInterface_Messaging));
    if (!g_task || !g_msg || !g_msg->RegisterListener(g_handle, "SKSE", OnSkseMessage)) {
        sentai::Log("SKSE task or messaging interface unavailable");
        return false;
    }
    return true;
}

}  // extern "C"

BOOL WINAPI DllMain(HINSTANCE, DWORD reason, LPVOID reserved) {
    if (reason == DLL_PROCESS_DETACH) {
        // Reached when the game ends through ExitProcess (a normal quit, or a fatal path inside the
        // game).  A crash or TerminateProcess never gets here, so a missing line is itself evidence.
        RawLog("Process detach: %s", reserved ? "game process is exiting (ExitProcess)" : "plugin unloaded");
        StopTicker();
        sentai::NpcVoiceStop();
        sentai::IpcStop();
    }
    return TRUE;
}

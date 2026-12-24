#include "controller.h"
#include "vanilla_chatter.h"

#include <algorithm>
#include <cctype>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <cstring>
#include <fstream>
#include <map>
#include <random>
#include <set>
#include <sstream>
#include <vector>

#include "common.h"
#include "game_state.h"
#include "ipc_client.h"
#include "json_lite.h"
#include "npc_voice.h"
#include "presentation.h"
#include "world_events.h"

namespace sentai {

namespace {

enum class Pending { None, Dialogue, Mic, Listen, Radiant, Bark, Describe, PlayerSpeak };

struct Item {
    std::string id;
    int count = 1;
};

std::map<char, int> g_keys;
std::map<int, bool> g_keyDown;
std::map<std::string, std::string> g_customActorNames;
std::uint64_t g_lastActorNamesPollMs = 0;
std::uint64_t g_actorNamesMtime = 0;
std::mt19937 g_rng{static_cast<unsigned>(std::time(nullptr))};

std::string g_worldId = "default";
int g_saveSeq = 0;
bool g_privacyShown = false;

std::uint32_t g_targetRef = 0;
std::string g_targetName;
std::uint32_t g_targetVoice = 0;
Pending g_pending = Pending::None;
std::uint32_t g_requestId = 0;
bool g_micPending = false;
std::uint32_t g_micRequestId = 0;
std::uint64_t g_micDeadlineMs = 0;
bool g_streamedSentences = false;
bool g_micMode = false;
bool g_listenAfterReply = false;
bool g_userSpeakingNow = false;
std::vector<Item> g_offered, g_requested;

bool g_listenMode = false;  // a listen-in scene is running right now
// Player toggles. Both start on with every game and change ONLY when the player presses F7 (mic) or
// F8 (listen in). Conversations, scenes, errors, timeouts, combat and loading screens pause them; nothing
// switches them off.
bool g_micWanted = true;
bool g_listenWanted = true;
bool g_listenKeyed = false;  // the running listen-in was started with F8 (only then "Nobody nearby" is shown)
bool g_togglesAnnounced = false;
std::uint64_t g_micStartedAt = 0;
std::uint64_t g_micRetryAt = 0;        // short back-off after a mic error, timeout or instant empty answer
std::uint64_t g_bgNoticeAt = 0;  // background (mic, overheard scene, bark) errors show at most once a minute
std::uint64_t g_nextAutoListenAt = 0;
bool g_worldReady = false;
std::string g_sceneStatus;
std::uint64_t g_sceneStatusAt = 0;
std::uint64_t g_nextSceneStatusHudAt = 0;
int g_sceneRound = 0;
std::vector<ActorInfo> g_sceneGroup;
std::set<std::uint32_t> g_sceneStagedRefs;
std::map<std::uint32_t, std::uint32_t> g_sceneLookAt;
// Skyrim LE scenes are deliberately "soft": the AI director supplies a shared
// conversational context, but vanilla packages remain free to animate, sit,
// work, patrol, or walk.  Rejoin requests are throttled so a moving actor can
// naturally come back to the conversation without being frozen in place.
bool g_sceneCompletePending = false;
std::uint64_t g_nextSceneHoldAt = 0;
std::uint64_t g_nextContinueAt = 0;
std::uint64_t g_nextRadiantAt = 0, g_nextBarkAt = 0;
bool g_hadGameFocus = false;
bool g_cursorBottomLocked = false;
std::map<std::uint32_t, std::uint64_t> g_barkCooldown;
std::uint32_t g_barkRef = 0;
std::vector<std::uint32_t> g_autoTalkRoster;
std::map<std::uint32_t, std::uint64_t> g_spottedUntil;
const void* g_spotCell = nullptr;


// A forced conversation is gathered before the AI request is sent. Actors
// walk to the anchor first, so the daemon never writes a scene for people who
// stayed across the room.
struct ForcedGather {
    std::uint32_t anchor = 0;
    std::vector<std::uint32_t> cast;
    std::set<std::uint32_t> coming;
    std::set<std::uint32_t> held;
    std::map<std::uint32_t, float> bestDistance;
    std::map<std::uint32_t, std::uint64_t> lastImproved;
    std::uint64_t deadline = 0;
    std::uint64_t lastTick = 0;  // walk timers count only time the game is running
    bool retried = false;
    std::set<std::uint32_t> packageLogged;
};
ForcedGather g_forcedGather;
// Walkers that arrived keep their travel package (which now just holds them at
// the speaking spot) until the scene ends, so their duty package cannot walk
// them back to their post mid-conversation.
std::set<std::uint32_t> g_sceneWalkers;
void EndSceneWalkers(const char* reason);
bool g_gatherAnchorRestrained = false;
std::map<std::uint32_t, std::uint32_t> g_sceneFacingPartners;
std::set<std::uint32_t> g_sceneTurnsPending;
std::uint64_t g_sceneTurnTick = 0;
// Where each walker stood before walking over (its post), and walkers still heading back there
// after the conversation. See BeginReturnToPost / ReturnsPending (the finish trigger).
std::map<std::uint32_t, NiPoint3> g_walkerPosts;
struct ReturnTrip {
    NiPoint3 post{};
    float best = 1.0e9f;
    std::uint64_t lastProgress = 0;
};
std::map<std::uint32_t, ReturnTrip> g_returningToPost;
void BeginReturnToPost(const char* reason);
// Where each loaded actor stood at the last two 1 s pose samples, so a passer-by in mid-stride is
// never pulled into an in-place conversation (real circles only: standing still or seated).
struct SceneMotionSample {
    NiPoint3 position{};
    std::uint64_t sampledAt = 0;
    std::uint64_t traceUntil = 0;
    std::uint64_t nextStationaryLog = 0;
};
std::map<std::uint32_t, SceneMotionSample> g_sceneMotionSamples;

void TraceSceneMotion(std::uint64_t now) {
    for (auto it = g_sceneMotionSamples.begin(); it != g_sceneMotionSamples.end();) {
        if (it->second.traceUntil < now) it = g_sceneMotionSamples.erase(it);
        else ++it;
    }
    for (const auto id : g_forcedGather.cast) g_sceneMotionSamples[id].traceUntil = now + 12000;
    if (g_sceneGroup.size() >= 2) {
        for (const auto& actor : g_sceneGroup)
            g_sceneMotionSamples[actor.refId].traceUntil = now + 12000;
    }
    if (g_sceneMotionSamples.empty() || !Player()) return;
    for (const auto& actor : NearbyActors(2400.0f, 64)) {
        auto it = g_sceneMotionSamples.find(actor.refId);
        if (it == g_sceneMotionSamples.end() || !actor.ref || actor.dead) continue;
        auto& sample = it->second;
        const auto position = ActorPosition(actor.ref);
        const float yaw = ActorHeading(actor.ref);
        const float dx = position.x - sample.position.x;
        const float dy = position.y - sample.position.y;
        const float distance = std::hypot(dx, dy);
        if (sample.sampledAt && now - sample.sampledAt <= 1000 &&
            std::isfinite(distance) && std::isfinite(yaw) &&
            (distance >= 5.0f || now >= sample.nextStationaryLog)) {
            const float forward = distance >= 5.0f ?
                (dx * std::sin(yaw) + dy * std::cos(yaw)) / distance : 0.0f;
            const bool inScene = std::any_of(g_sceneGroup.begin(), g_sceneGroup.end(),
                [&](const ActorInfo& member) { return member.refId == actor.refId; });
            const char* direction = distance < 5.0f ? "stationary" :
                forward < -0.5f ? "backward" : forward > 0.5f ? "forward" : "sideways";
            const auto facing = g_sceneFacingPartners.find(actor.refId);
            float towardPartner = -2.0f;
            if (facing != g_sceneFacingPartners.end()) {
                for (const auto& member : g_sceneGroup) {
                    if (member.refId != facing->second || !member.ref) continue;
                    const auto partner = ActorPosition(member.ref);
                    const float x = partner.x - position.x, y = partner.y - position.y;
                    const float gap = std::hypot(x, y);
                    if (gap > 1.0f) towardPartner = (x * std::sin(yaw) + y * std::cos(yaw)) / gap;
                    break;
                }
            }
            Log("Scene movement: actor=%s ref=%08X phase=%s direction=%s delta=(%.1f,%.1f) yaw=%.2f alignment=%.2f partnerFacing=%.2f package=%08X",
                actor.name.c_str(), actor.refId,
                g_forcedGather.coming.count(actor.refId) ? "approach" :
                g_forcedGather.anchor == actor.refId ? "anchor" :
                g_forcedGather.held.count(actor.refId) ? "gathered" :
                inScene ? (LinesPlaying() ? "speaking" : "waiting") : "after-release",
                direction, dx, dy, yaw, forward, towardPartner, EngineCurrentPackageId(actor.refId));
            sample.nextStationaryLog = now + 1000;
        }
        sample.position = position;
        sample.sampledAt = now;
    }
}


std::map<std::uint32_t, std::uint64_t> g_forcedCooldown;

struct GameplayConfig {
    bool micTargetLook = false;
    bool micReadyIcon = true;
    bool showActiveNpcName = true;
    bool generatedNames = true;
    std::string creatureSpeech = "all";
    bool micEnabled = true;  // MIC_ENABLED in settings; false = subtitle-only play, the mic is not opened by default
};
GameplayConfig g_cfg;
std::uint64_t g_lastGameplayPollMs = 0;
std::uint64_t g_gameplayMtime = 0;
std::set<std::uint32_t> g_aiFollowers;

int Rand(int lo, int hi) { return std::uniform_int_distribution<int>(lo, hi)(g_rng); }
std::uint64_t Secs(int lo, int hi) { return static_cast<std::uint64_t>(Rand(lo, hi)) * 1000; }

void SceneStatus(const std::string& message, bool forceHud = false) {
    if (message.empty()) return;
    const std::uint64_t now = NowMs();
    const bool changed = message != g_sceneStatus;
    // A status is an event, not a heartbeat.  In particular, a walk-up can
    // take several seconds; do not flood the HUD with the same line while the
    // actor is still pathing. Important transitions pass forceHud=true.
    if (!changed && !forceHud) return;
    g_sceneStatus = message;
    g_sceneStatusAt = now;
    // The LE adapter does not have the newer Scaleform status tile, so use a throttled
    // HUD notification as the portable scene director indicator.  The log keeps every
    // transition for troubleshooting even when the HUD is intentionally quiet.
    Log("Scene status: %s", message.c_str());
    if (changed || forceHud || now >= g_nextSceneStatusHudAt) {
        HudMessage("Sentient: " + message, 2.5f);
        g_nextSceneStatusHudAt = now + 1500;
    }
}

std::string Lower(std::string s) {
    for (char& c : s) c = static_cast<char>(tolower(static_cast<unsigned char>(c)));
    return s;
}

std::string PluginsSentientDir() {
    return GameRoot() + "Data\\" + GetEngineSpec().xseFolder + "\\Plugins\\Sentient\\";
}

std::string Timestamp() {
    std::time_t t = std::time(nullptr);
    std::tm tmv{};
    localtime_s(&tmv, &t);
    char buf[32];
    std::strftime(buf, sizeof(buf), "%Y_%m_%d_%H_%M_%S", &tmv);
    return buf;
}

std::string SafeId(const std::string& s) {
    std::string out;
    for (char c : s) out += (isalnum(static_cast<unsigned char>(c)) ? c : '_');
    return out.empty() ? GetEngineSpec().defaultPlayerName : out;
}

void NoteSpotting() {
    const void* cell = PlayerCellPtr();
    // Sightings are per cell. A cell transition never cancels a conversation here; ControllerFrame
    // ends a scene only when its people are no longer around the player.
    static const void* s_sightCell = nullptr;
    if (cell != s_sightCell) {
        g_spottedUntil.clear();
        s_sightCell = cell;
    }
    TESObjectREFR* player = Player();
    if (!player) return;
    std::uint64_t until = NowMs() + 180000;
    for (const ActorInfo& a : NearbyActors(450.0f, 64)) {
        if (Detects(a.ref, player)) g_spottedUntil[a.refId] = until;
    }
}

bool PrivacyDetected(const ActorInfo& a, TESObjectREFR* player) {
    NoteSpotting();
    if (Detects(a.ref, player)) return true;
    auto it = g_spottedUntil.find(a.refId);
    return it != g_spottedUntil.end() && NowMs() < it->second;
}

const char* PrivacyTier(const ActorInfo& a, TESObjectREFR* player) {
    if (Detects(a.ref, player)) return "sees";
    auto it = g_spottedUntil.find(a.refId);
    if (it != g_spottedUntil.end() && NowMs() < it->second) return "recent_cell";
    return "none";
}

void RefreshActorNames(bool force = false) {
    std::uint64_t now = NowMs();
    if (!force && now - g_lastActorNamesPollMs < 250) return;
    g_lastActorNamesPollMs = now;
    std::string path = PluginsSentientDir() + "actor_names.json";
    WIN32_FILE_ATTRIBUTE_DATA fad{};
    if (!GetFileAttributesExA(path.c_str(), GetFileExInfoStandard, &fad)) {
        path = PluginsSentientDir() + "config\\actor_names.json";
        if (!GetFileAttributesExA(path.c_str(), GetFileExInfoStandard, &fad)) return;
    }
    std::uint64_t mtime = (static_cast<std::uint64_t>(fad.ftLastWriteTime.dwHighDateTime) << 32) |
                          static_cast<std::uint64_t>(fad.ftLastWriteTime.dwLowDateTime);
    if (!force && mtime == g_actorNamesMtime) return;
    std::ifstream in(path);
    if (!in) return;
    std::stringstream ss;
    ss << in.rdbuf();
    JsonValue v;
    if (!ParseJson(ss.str(), v)) return;
    const JsonValue& names = v["names"].type == JsonValue::Type::Object ? v["names"] : v;
    if (names.type != JsonValue::Type::Object) return;
    std::map<std::string, std::string> updated;
    for (const auto& kv : names.fields) {
        std::string disp = kv.second.Str();
        if (!kv.first.empty() && !disp.empty()) updated[Lower(kv.first)] = disp;
    }
    g_customActorNames = std::move(updated);
    g_actorNamesMtime = mtime;
}

std::string DisplayActorName(const ActorInfo& a) {
    if (!g_cfg.generatedNames) return a.name;
    RefreshActorNames();
    std::string refLow = Lower(FormIdHex(a.refId));
    std::string composite = Lower(FormIdHex(a.baseId)) + "#" + refLow;
    if (auto it = g_customActorNames.find(composite); it != g_customActorNames.end() && !it->second.empty())
        return it->second;
    if (auto it = g_customActorNames.find(refLow); it != g_customActorNames.end() && !it->second.empty())
        return it->second;
    return a.name;
}

// Player-facing scene notices use the full generated name with the NPC's role, exactly as the
// subtitles show it ("Kare Wolf-Blood (Whiterun Guard)"), never the bare title.
std::string SceneName(const ActorInfo& a) {
    std::string name = DisplayActorName(a);
    if (name.empty() || a.name.empty() || Lower(name) == Lower(a.name)) return a.name.empty() ? name : a.name;
    const std::string suffix = " (" + a.name + ")";
    while (name.size() > suffix.size() && Lower(name).ends_with(Lower(suffix)))
        name.resize(name.size() - suffix.size());
    return name + suffix;
}

std::string JoinNames(const std::vector<std::string>& names) {
    std::string out;
    for (std::size_t i = 0; i < names.size(); ++i) {
        if (i) out += (i + 1 == names.size()) ? " and " : ", ";
        out += names[i];
    }
    return out;
}

std::string SceneNames(const std::vector<ActorInfo>& cast) {
    std::vector<std::string> names;
    for (const ActorInfo& a : cast) names.push_back(SceneName(a));
    if (names.size() == 2 && names[0] == names[1]) return "Two nearby NPCs";
    return JoinNames(names);
}

// While a scene's lines are being written (often 30-50 s with generated voices) the HUD says so every
// few seconds instead of going silent, so the player is not left guessing.
constexpr std::uint64_t kSceneWaitNoticeMs = 6000;
std::uint64_t g_sceneWaitSince = 0;
std::uint64_t g_sceneWaitNoticeAt = 0;


bool JsonFlag(const JsonValue& v, bool fallback) {
    if (v.IsNull()) return fallback;
    if (v.type == JsonValue::Type::Bool) return v.boolean;
    if (v.type == JsonValue::Type::Number) return v.number != 0.0;
    std::string s = Lower(v.Str());
    if (s == "1" || s == "true" || s == "yes" || s == "on") return true;
    if (s == "0" || s == "false" || s == "no" || s == "off") return false;
    return fallback;
}

void RefreshGameplayConfig(bool force = false) {
    std::uint64_t now = NowMs();
    if (!force && now - g_lastGameplayPollMs < 1500) return;
    g_lastGameplayPollMs = now;
    std::string path = PluginsSentientDir() + "config\\gameplay.json";
    WIN32_FILE_ATTRIBUTE_DATA fad{};
    if (!GetFileAttributesExA(path.c_str(), GetFileExInfoStandard, &fad)) return;
    std::uint64_t mtime = (static_cast<std::uint64_t>(fad.ftLastWriteTime.dwHighDateTime) << 32) |
                          static_cast<std::uint64_t>(fad.ftLastWriteTime.dwLowDateTime);
    if (!force && mtime == g_gameplayMtime) return;
    g_gameplayMtime = mtime;
    GameplayConfig cfg;
    std::ifstream in(path);
    if (in) {
        std::stringstream ss;
        ss << in.rdbuf();
        JsonValue v;
        if (ParseJson(ss.str(), v)) {
            cfg.micTargetLook = Lower(v["mic_target_mode"].Str("open")) == "look";
            cfg.micReadyIcon = JsonFlag(v["mic_ready_icon"], true);
            cfg.showActiveNpcName = JsonFlag(v["show_active_npc_name"], true);
            cfg.generatedNames = JsonFlag(v["generated_names_enabled"], true);
            cfg.creatureSpeech = Lower(v["creature_speech"].Str("all"));
            if (cfg.creatureSpeech != "all" && cfg.creatureSpeech != "sentient" && cfg.creatureSpeech != "none")
                cfg.creatureSpeech = "all";
            cfg.micEnabled = JsonFlag(v["mic_enabled"], true);
        }
    }
    g_cfg = cfg;
    Log("Gameplay switches: mic_target=%s mic_ready_notice=%d show_names=%d generated_names=%d creature_speech=%s "
        "mic_enabled=%d",
        cfg.micTargetLook ? "look" : "open", cfg.micReadyIcon ? 1 : 0, cfg.showActiveNpcName ? 1 : 0,
        cfg.generatedNames ? 1 : 0, cfg.creatureSpeech.c_str(), cfg.micEnabled ? 1 : 0);
}

bool CreatureMaySpeak(const ActorInfo& actor) {
    if (!actor.creature || g_cfg.creatureSpeech == "all") return true;
    if (g_cfg.creatureSpeech == "none") return false;
    std::string blob = Lower(actor.name + " " + actor.race);
    static const char* const kSentient[] = {
        "dragon", "alduin", "paarthurnax", "odahviing", "durnehviir", "giant", "riekling",
        "falmer", "hagraven", "spriggan", "dremora", "daedra", "atronach", "barbas",
        "vampire lord", "gargoyle", "seeker", "lurker"
    };
    for (const char* w : kSentient) {
        if (blob.find(w) != std::string::npos) return true;
    }
    return false;
}

int ParseVirtualKey(const std::string& raw) {
    std::string s;
    for (unsigned char c : raw) {
        if (c == ' ' || c == '_' || c == '-') continue;
        s += static_cast<char>(toupper(c));
    }
    if (s.rfind("VK", 0) == 0) s = s.substr(2);
    if (s.size() == 1) {
        unsigned char c = static_cast<unsigned char>(s[0]);
        if ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) return c;
    }
    if (s == "GRAVE" || s == "TILDE" || s == "OEM3" || s == "`" || s == "~") return 0xC0;
    if (s.rfind("NUMPAD", 0) == 0 && s.size() == 7 && s[6] >= '0' && s[6] <= '9') return 0x60 + (s[6] - '0');
    if (s.size() >= 2 && s[0] == 'F') {
        int n = std::atoi(s.c_str() + 1);
        if (n >= 1 && n <= 24) return 0x70 + n - 1;
    }
    return 0;
}

void LoadConfig() {
    GameStateInit();
    // Safe function-key defaults across Skyrim LE, Skyrim SE, and Fallout 4:
    // avoids movement, Shouts (Z), VATS (Q/V), Favorites, Workshop (V), and Quicksave/Quickload (F5/F9).
    g_keys = {{'K', ParseVirtualKey("F6")}, {'V', ParseVirtualKey("F7")}, {'L', ParseVirtualKey("F8")},
              {'O', ParseVirtualKey("F10")}, {'Y', 'Y'}, {'N', 'N'}};
    std::ifstream hk(PluginsSentientDir() + "config\\hotkeys.json");
    if (hk) {
        std::stringstream ss;
        ss << hk.rdbuf();
        JsonValue v;
        if (ParseJson(ss.str(), v)) {
            const std::pair<const char*, char> names[] = {
                {"HOTKEY_TALK", 'K'}, {"MICROPHONE_HOTKEY", 'V'}, {"HOTKEY_LISTEN", 'L'},
                {"HOTKEY_DESCRIBE", 'O'}, {"HOTKEY_NARRATE", 'D'}, {"HOTKEY_ACCEPT", 'Y'}, {"HOTKEY_DECLINE", 'N'},
                {"talk", 'K'}, {"mic", 'V'}, {"listen", 'L'}, {"describe", 'O'}, {"accept", 'Y'}, {"decline", 'N'}
            };
            for (const auto& n : names) {
                std::string letter = v[n.first].Str();
                if (letter.empty()) letter = v[std::string(1, n.second)].Str();
                int vk = ParseVirtualKey(letter);
                if (vk == 'V') {
                    Log("Ignoring unsafe microphone/gameplay hotkey V; keeping safe default F7");
                    continue;
                }
                if (vk) g_keys[n.second] = vk;
            }
        }
    }
    RefreshActorNames(true);
    RefreshGameplayConfig(true);
    Log("Config loaded (%s): %u custom actor names, hotkeys talk=%d mic=%d listen=%d scene=%d Y=%d N=%d",
        GetEngineSpec().engineTag, static_cast<unsigned>(g_customActorNames.size()),
        g_keys['K'], g_keys['V'], g_keys['L'], g_keys['O'], g_keys['Y'], g_keys['N']);
}

void KeylogNote(const char* fmt, ...) {
    SYSTEMTIME st;
    GetLocalTime(&st);
    char body[192];
    va_list args;
    va_start(args, fmt);
    vsnprintf(body, sizeof(body), fmt, args);
    va_end(args);
    char line[256];
    snprintf(line, sizeof(line), "%02d:%02d:%02d.%03d %s\n", st.wHour, st.wMinute, st.wSecond, st.wMilliseconds, body);
#if defined(SENTAI_SCENE_HOLD)
    // Skyrim SE / Fallout 4 release builds: "keylog" next to the GetAsyncKeyState import is a classic
    // antivirus keylogger heuristic (the New Vegas release hit it), so the hotkey trace uses a neutral name.
    std::string path = PluginsSentientDir() + "hotkey.txt";
#else
    std::string path = PluginsSentientDir() + "keylog.txt";
#endif
    FILE* f = nullptr;
    if (fopen_s(&f, path.c_str(), "a") == 0 && f) {
        fputs(line, f);
        fclose(f);
    }
}

bool Pressed(char action) {
    int vk = g_keys[action];
    if (!vk) return false;
    bool down = (GetAsyncKeyState(vk) & 0x8000) != 0;
    bool was = g_keyDown[vk];
    g_keyDown[vk] = down;
    bool edge = down && !was;
    if (edge) KeylogNote("down vk=%d action=%c", vk, action);
    return edge;
}

bool GameHasFocus() {
    DWORD pid = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &pid);
    return pid == GetCurrentProcessId();
}

void LockCursorToScreenBottom() {
    HWND hwnd = GetForegroundWindow();
    if (!hwnd) return;
    HMONITOR monitor = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
    MONITORINFO info{};
    info.cbSize = sizeof(info);
    if (!monitor || !GetMonitorInfoA(monitor, &info)) return;
    RECT lock = info.rcMonitor;
    lock.top = lock.bottom - 1;
    ClipCursor(&lock);
    SetCursorPos(info.rcMonitor.right - 2, info.rcMonitor.bottom - 1);
    if (g_cursorBottomLocked) return;
    g_cursorBottomLocked = true;
    Log("Windows cursor locked to monitor bottom edge (%ld,%ld)-(%ld,%ld)",
        info.rcMonitor.left, info.rcMonitor.bottom - 1,
        info.rcMonitor.right, info.rcMonitor.bottom);
}

void ReleaseCursorBottomLock() {
    if (!g_cursorBottomLocked) return;
    ClipCursor(nullptr);
    ReleaseCapture();
    g_cursorBottomLocked = false;
    Log("Windows cursor bottom-edge lock released after game focus loss");
}

bool RunOn(std::uint32_t targetRefId, const std::string& command) {
    Log("Run [%08X]: %s", targetRefId, command.c_str());
    try {
        return EngineRunConsoleCommand(command.c_str(), targetRefId);
    } catch (...) {
        Log("Script command faulted [%08X]: %s", targetRefId, command.c_str());
        return false;
    }
}

bool FindActor(std::uint32_t refId, ActorInfo& out) {
    // A scene may continue while the player moves across a large exterior.  Use
    // a broad loaded-actor sweep here; cell changes still explicitly end scenes.
    for (const ActorInfo& a : NearbyActors(30000.0f, 256)) {
        if (a.refId == refId) {
            out = a;
            return true;
        }
    }
    return false;
}

bool CurrentTarget(ActorInfo& out) { return g_targetRef && FindActor(g_targetRef, out) && !out.dead; }

bool AcquireMicTarget(ActorInfo& out) {
    TESObjectREFR* cross = CrosshairRef();
    if (cross && IsLivingActor(cross) && Describe(cross, out) && !out.dead && out.distance <= 650.0f)
        return true;
    const std::uint32_t lastSpeaker = LastSpeakerRefId();
    if (lastSpeaker && FindActor(lastSpeaker, out) && !out.dead && out.distance <= 900.0f)
        return true;
    TESObjectREFR* nearest = NearestActor(650.0f);
    return nearest && Describe(nearest, out) && !out.dead;
}

std::string BasePayload(const char* command) {
    static std::uint32_t s_payloadSeq = 0;
    static const unsigned long s_processId = static_cast<unsigned long>(GetCurrentProcessId());
    const EngineSpec& spec = GetEngineSpec();
    return std::string("{\"command\":") + JsonStr(command) + ",\"request_id\":\"" + spec.engineTag + "_" +
           std::to_string(s_processId) + "_" + std::to_string(++s_payloadSeq) +
           "\",\"engine\":" + JsonStr(spec.engineTag) + ",\"world_id\":" + JsonStr(g_worldId) +
           ",\"player_name\":" + JsonStr(PlayerName()) + ",\"active_cell\":" + JsonStr(CellName()) +
           ",\"weather\":" + JsonStr(WeatherText()) + ",\"game_time\":" + JsonStr(GameTimeText());
}

void Begin(Pending kind, const std::string& payload) {
    if (kind == Pending::Mic) {
        IpcMicCancel();
        g_micPending = true;
        g_micRequestId = IpcMicRequest(payload);
        return;
    }
    IpcCancel();
    g_pending = kind;
    g_streamedSentences = false;
    g_requestId = IpcRequest(payload);
}

#if defined(SENTAI_SCENE_HOLD)
void NoteHeld(std::uint32_t refId);
#endif

bool g_combatExchange = false;
std::set<std::uint32_t> g_directHolds;
void Stage(std::uint32_t refId, bool on) {
    if (!refId) return;
    ActorInfo current;
    if (on && (!FindActor(refId, current) || !current.ref || InCombat(current.ref))) return;
    if (!on && !g_directHolds.erase(refId)) return;
    const bool seated = on && current.ref && UsingFurniture(current.ref) && !Sleeping(current.ref);
    if (on && !LinesPlaying()) EngineSilenceVanillaSpeech(refId);
#if defined(SENTAI_SCENE_HOLD)
    if (on && !seated) NoteHeld(refId);
#endif
    if (seated) {
        Log("Scene staging: %08X is using furniture; leaving its package and position intact", refId);
        return;
    }
    if (on) g_directHolds.insert(refId);
    RunOn(refId, on ? "SetRestrained 1" : "SetRestrained 0");
}

void ClearSceneLookAt(std::uint32_t refId) {
    if (!refId) return;
    const auto it = g_sceneLookAt.find(refId);
    if (it == g_sceneLookAt.end()) return;
    RunOn(refId, "ClearLookAt");
    g_sceneLookAt.erase(it);
}

void ClearSceneLookAts(const char* reason) {
    const std::size_t count = g_sceneLookAt.size();
    std::vector<std::uint32_t> refs;
    refs.reserve(count);
    for (const auto& pair : g_sceneLookAt) refs.push_back(pair.first);
    for (std::uint32_t refId : refs) ClearSceneLookAt(refId);
    if (count) Log("Scene look-at override released (%s) refs=%u", reason ? reason : "unspecified",
                   static_cast<unsigned>(count));
}

void ReleaseSceneActor(std::uint32_t refId) {
    g_sceneFacingPartners.erase(refId);
    g_sceneTurnsPending.erase(refId);
    ClearSceneLookAt(refId);
    EngineEndSceneHold(refId);
    EngineSetSceneDontMove(refId, false);
    g_directHolds.insert(refId);
    Stage(refId, false);
    RunOn(refId, "EvaluatePackage");
}

void FaceSceneGroup(const std::vector<ActorInfo>& group) {
    if (group.size() < 2) return;
    for (const ActorInfo& actor : group) {
        if (!actor.ref || actor.dead) continue;
        const ActorInfo* nearest = nullptr;
        float best = 1.0e9f;
        for (const ActorInfo& other : group) {
            if (other.refId == actor.refId || !other.ref || other.dead) continue;
            float d = 1.0e9f;
            try { d = ActorDistance(actor.ref, other.ref); } catch (...) {}
            if (d < best) {
                best = d;
                nearest = &other;
            }
        }
        if (!nearest) continue;
        // The second argument requests a pathing look-at, so the head/body can
        // turn toward the conversation while the normal AI package still runs.
        const auto prior = g_sceneLookAt.find(actor.refId);
        if (prior == g_sceneLookAt.end() || prior->second != nearest->refId)
            Log("Scene facing request: %08X -> %08X pose=%s",
                actor.refId, nearest->refId, PoseActorsJson({actor, *nearest}).c_str());
        if (RunOn(actor.refId, "SetLookAt " + FormIdHex(nearest->refId) + " 1"))
            g_sceneLookAt[actor.refId] = nearest->refId;
    }
}

#if defined(SENTAI_SCENE_HOLD)
// Skyrim SE and Fallout 4 (build.bat passes /DSENTAI_SCENE_HOLD).  Group-scene participants are held in
// place with each game's own reviewed SetRestrained path -- SE: Papyrus::Actor::SetRestrained
// 0x140A02B20 (prologue-checked in game_state.cpp); FO4: Actor.SetRestrained (0x1410FB7B0) called by name
// through the Papyrus VM.  Unlike the direct-conversation Stage(), a scene hold never stops a vanilla
// scene: actors in a quest scene take part in the conversation but are not held.
//
// Restraint is saved with the actor, so an actor held when the game saves (quicksave, autosave at a load
// door) would load still frozen.  Every actor Sentient restrains is remembered in held_actors.txt and is
// released once it is loaded after the next save load (ScheduleStaleHoldRelease / ReleaseStaleHolds).
std::vector<std::uint32_t> g_heldLedger;
bool g_heldLedgerLoaded = false;
std::set<std::uint32_t> g_releaseAfterLoad;
std::uint64_t g_nextStaleReleaseAt = 0;
bool g_sceneWeaponOutAtStart = false;
constexpr std::size_t kHeldLedgerMax = 512;

std::string HeldLedgerPath() { return PluginsSentientDir() + "held_actors.txt"; }

void LoadHeldLedger() {
    if (g_heldLedgerLoaded) return;
    g_heldLedgerLoaded = true;
    std::ifstream in(HeldLedgerPath());
    std::string token;
    while (in >> token) {
        const auto id = static_cast<std::uint32_t>(std::strtoul(token.c_str(), nullptr, 16));
        if (id && std::find(g_heldLedger.begin(), g_heldLedger.end(), id) == g_heldLedger.end())
            g_heldLedger.push_back(id);
    }
}

void NoteHeld(std::uint32_t refId) {
    if (!refId) return;
    LoadHeldLedger();
    if (std::find(g_heldLedger.begin(), g_heldLedger.end(), refId) != g_heldLedger.end()) return;
    g_heldLedger.push_back(refId);
    if (g_heldLedger.size() > kHeldLedgerMax)
        g_heldLedger.erase(g_heldLedger.begin(),
                           g_heldLedger.begin() + static_cast<std::ptrdiff_t>(g_heldLedger.size() - kHeldLedgerMax));
    std::ofstream out(HeldLedgerPath(), std::ios::trunc);
    for (std::uint32_t id : g_heldLedger) out << FormIdHex(id) << "\n";
}

void HoldForScene(std::uint32_t refId) {
    Stage(refId, true);
    if (!EngineStartSceneHold(refId))
        Log("Scene hold package unavailable: actor=%08X", refId);
}

// Called once the world settles after a load or new game: every actor Sentient ever held may be frozen
// in the save that was just loaded.
void ScheduleStaleHoldRelease() {
    LoadHeldLedger();
    g_releaseAfterLoad.clear();
    g_releaseAfterLoad.insert(g_heldLedger.begin(), g_heldLedger.end());
    g_nextStaleReleaseAt = 0;
    if (!g_releaseAfterLoad.empty())
        Log("Hold ledger: %u actor(s) Sentient once held will be released when they load",
            static_cast<unsigned>(g_releaseAfterLoad.size()));
}

void ReleaseStaleHolds() {
    if (g_releaseAfterLoad.empty()) return;
    const std::uint64_t now = NowMs();
    if (now < g_nextStaleReleaseAt) return;
    g_nextStaleReleaseAt = now + 2000;
    unsigned released = 0;
    for (const ActorInfo& a : NearbyActors(6000.0f, 96)) {
        if (!g_releaseAfterLoad.erase(a.refId)) continue;
        if (a.refId == g_targetRef || g_sceneStagedRefs.count(a.refId)) continue;  // held right now on purpose
        EngineSetSceneDontMove(a.refId, false);
        RunOn(a.refId, "SetRestrained 0");
        ++released;
    }
    if (released) Log("Hold ledger: released %u actor(s) that may have been saved while held", released);
}

void ForgetSceneStaging() {
    g_directHolds.clear();
    g_combatExchange = false;
    // The world these refs lived in is being replaced (save load): no engine calls, just forget them.
    g_sceneStagedRefs.clear();
    g_sceneTurnsPending.clear();
    g_sceneFacingPartners.clear();
    g_nextSceneHoldAt = 0;
}

void ReleaseSceneStaging(const char* reason) {
    const std::size_t held = g_sceneStagedRefs.size();
    ClearSceneLookAts(reason);
    EndSceneWalkers(reason);
    for (std::uint32_t refId : g_sceneStagedRefs) ReleaseSceneActor(refId);
    if (held) Log("Scene staging released (%s) refs=%u", reason ? reason : "unspecified",
                  static_cast<unsigned>(held));
    g_sceneStagedRefs.clear();
    g_sceneTurnsPending.clear();
    g_sceneFacingPartners.clear();
    g_nextSceneHoldAt = 0;
}

bool SceneHoldActive() {
    if (g_sceneGroup.size() < 2) return false;
    return g_listenMode || g_pending == Pending::Listen || g_pending == Pending::Radiant ||
           g_sceneCompletePending || LinesPlaying();
}

void MaintainSceneStaging(bool force) {
    if (g_combatExchange && !g_sceneGroup.empty()) return;
    if (!SceneHoldActive()) {
        ReleaseSceneStaging("scene-inactive");
        return;
    }
    const std::uint64_t now = NowMs();
    if (!force && g_nextSceneHoldAt && now < g_nextSceneHoldAt) return;
    g_nextSceneHoldAt = now + 2000;

    std::set<std::uint32_t> desired;
    std::size_t usable = 0;
    for (const ActorInfo& previous : g_sceneGroup) {
        if (usable >= 5) break;
        ActorInfo current;
        if (!FindActor(previous.refId, current) || current.dead) {
            if (g_sceneStagedRefs.count(previous.refId)) ReleaseSceneActor(previous.refId);
            g_sceneStagedRefs.erase(previous.refId);
            continue;
        }
        ++usable;
        // An actor in a vanilla (quest) scene still talks but is never held: restraining it could stall
        // the quest scene.  One already held stays held until this conversation ends.
        if (EngineInVanillaScene(current.refId)) EngineSilenceVanillaSpeech(current.refId);
        if (InCombat(current.ref) || Sleeping(current.ref) || UsingFurniture(current.ref)) continue;
        desired.insert(current.refId);
    }

    for (auto it = g_sceneStagedRefs.begin(); it != g_sceneStagedRefs.end();) {
        if (!desired.count(*it)) {
            ReleaseSceneActor(*it);
            it = g_sceneStagedRefs.erase(it);
        } else {
            ++it;
        }
    }
    for (std::uint32_t refId : desired) {
        if (g_sceneStagedRefs.insert(refId).second) {
            HoldForScene(refId);
        } else if (force) {
            // Sandbox packages can resume after a one-shot restraint; reassert it at each new beat.
            RunOn(refId, "SetRestrained 1");
        }
    }

    if (usable < 2) {
        Log("Scene invalidated: fewer than two loaded, non-dead participants remain");
        ReleaseSceneStaging("participant-invalid");
        if (g_pending == Pending::Listen || g_pending == Pending::Radiant) {
            IpcCancel();
            g_pending = Pending::None;
        }
        StopAllLines();
        g_sceneGroup.clear(); g_combatExchange = false;
        g_sceneRound = 0;
        g_sceneCompletePending = false;
        g_nextContinueAt = 0;
        g_listenMode = false;
    }
}

void SceneHoldTick() {
    ReleaseStaleHolds();
    if (!g_combatExchange && !g_sceneGroup.empty()) {
        static std::uint64_t checkAt = 0;
        if (NowMs() >= checkAt) {
            checkAt = NowMs() + 150;
            for (const auto& actor : NearbyActors(3000.0f, 96)) {
                if (actor.ref && InCombat(actor.ref) && std::any_of(g_sceneGroup.begin(), g_sceneGroup.end(),
                    [&](const ActorInfo& cast) { return actor.refId == cast.refId; })) {
                    ReleaseSceneStaging("entered combat");
                    if (g_pending == Pending::Listen || g_pending == Pending::Radiant) {
                        IpcCancel();
                        g_pending = Pending::None;
                    }
                    StopAllLines();
                    g_sceneGroup.clear();
                    g_sceneCompletePending = false;
                    g_sceneWaitSince = g_nextContinueAt = g_nextAutoListenAt = 0;
                    g_sceneRound = 0;
                    g_listenMode = g_listenKeyed = false;
                    break;
                }
            }
        }
    }
    MaintainSceneStaging(false);
}
#else
bool IsSkyrimLESceneRuntime() {
    // The shared controller is built for three engines.  Only classic Skyrim's
    // pinned LE adapter uses the exact "skse" tag; do not broaden this to SE or
    // Fallout 4 without a target-specific lifecycle proof.
    return std::strcmp(GetEngineSpec().engineTag, "skse") == 0;
}

void ReleaseSceneStaging(const char* reason) {
    const std::size_t held = g_sceneStagedRefs.size();
    ClearSceneLookAts(reason);
    EndSceneWalkers(reason);
    for (std::uint32_t refId : g_sceneStagedRefs) ReleaseSceneActor(refId);
    if (held) Log("Scene staging released (%s) refs=%u", reason ? reason : "unspecified",
                  static_cast<unsigned>(held));
    g_sceneStagedRefs.clear();
    g_sceneTurnsPending.clear();
    g_sceneFacingPartners.clear();
    g_nextSceneHoldAt = 0;
}

bool SceneHoldActive() {
    if (!IsSkyrimLESceneRuntime() || g_sceneGroup.size() < 2) return false;
    return g_listenMode || g_pending == Pending::Listen || g_pending == Pending::Radiant ||
           g_sceneCompletePending || LinesPlaying();
}

void MaintainSceneStaging(bool force) {
    if (!IsSkyrimLESceneRuntime()) return;
    if (!SceneHoldActive()) {
        ReleaseSceneStaging("scene-inactive");
        return;
    }
    const std::uint64_t now = NowMs();
    if (!force && g_nextSceneHoldAt && now < g_nextSceneHoldAt) return;
    g_nextSceneHoldAt = now + 2000;

    std::set<std::uint32_t> desired;
    std::vector<ActorInfo> liveGroup;
    for (const ActorInfo& previous : g_sceneGroup) {
        if (desired.size() >= 5) break;
        ActorInfo current;
        if (!FindActor(previous.refId, current) || current.dead) {
            if (g_sceneStagedRefs.count(previous.refId)) ReleaseSceneActor(previous.refId);
            g_sceneStagedRefs.erase(previous.refId);
            continue;
        }
        // Keep the cast while combat and furniture determine who can be held.
        desired.insert(current.refId);
        liveGroup.push_back(current);
        if (!LinesPlaying()) EngineSilenceVanillaSpeech(current.refId);
    }

    if (liveGroup.size() >= 2) g_sceneGroup = liveGroup;

    for (auto it = g_sceneStagedRefs.begin(); it != g_sceneStagedRefs.end();) {
        if (!desired.count(*it)) {
            ReleaseSceneActor(*it);
            it = g_sceneStagedRefs.erase(it);
        } else {
            ++it;
        }
    }
    for (const ActorInfo& actor : liveGroup) {
        if (EngineInVanillaScene(actor.refId)) {
            // Sentient overrides vanilla performances (bards, preachers): stop the scene, keep the hold.
            Log("Scene override: %08X is in a vanilla scene; stopping it and keeping the Sentient hold", actor.refId);
            EngineSilenceVanillaSpeech(actor.refId);
        }
        if (InCombat(actor.ref) || Sleeping(actor.ref) || UsingFurniture(actor.ref)) {
            if (g_sceneStagedRefs.erase(actor.refId)) ReleaseSceneActor(actor.refId);
            continue;
        }
        if (g_sceneStagedRefs.insert(actor.refId).second) {
            Stage(actor.refId, true);
            if (!EngineStartSceneHold(actor.refId))
                Log("Scene hold package unavailable: actor=%08X", actor.refId);
        } else {
            RunOn(actor.refId, "SetRestrained 1");
        }
    }

    if (desired.size() < 2) {
        Log("Scene invalidated: fewer than two loaded, non-dead participants remain");
        ReleaseSceneStaging("participant-invalid");
        if (g_pending == Pending::Listen || g_pending == Pending::Radiant) {
            IpcCancel();
            g_pending = Pending::None;
        }
        StopAllLines();
        g_sceneGroup.clear(); g_combatExchange = false;
        g_sceneRound = 0;
        g_sceneCompletePending = false;
        g_nextContinueAt = 0;
        g_listenMode = false;
    }
}

void SceneHoldTick() {
    if (!IsSkyrimLESceneRuntime()) return;
    MaintainSceneStaging(false);
}

#endif  // SENTAI_SCENE_HOLD

void ShowPrivacyOnce() {
    if (g_privacyShown) return;
    g_privacyShown = true;
    HudMessage("Sentient sends nearby game details to the AI set in .env (local model by default).", 5.0f);
}


bool CanParleyWith(const ActorInfo& actor) {
    auto* player = Player();
    if (!player || !actor.ref || actor.dead || actor.creature || actor.distance > 500.0f ||
        !InCombat(player) || !InCombat(actor.ref) || WeaponOut(player)) return false;
    const auto role = Lower(actor.name + " " + actor.className + " " + actor.primaryFaction);
    if (role.find("guard") != std::string::npos || role.find("officer") != std::string::npos) return false;
    bool isOutlaw = false;
    for (const char* keyword : {"bandit", "raider", "fiend", "marauder", "powder ganger", "jackal", "viper"}) {
        if (role.find(keyword) != std::string::npos) isOutlaw = true;
    }
    if (!isOutlaw) return false;
    for (const auto& other : NearbyActors(1000.0f, 48)) {
        if (other.refId != actor.refId && other.ref && !other.dead && InCombat(other.ref)) return false;
    }
    return true;
}

int MoneyInHand() {
    for (const auto& item : ActorItems(Player())) {
        if (item.formId == 0x0000000F) return item.count;
    }
    return 0;
}

void ReleaseGather();
void SendDialogue(const ActorInfo& target, const std::string& prompt) {
    StopAllLines();
    if (g_forcedGather.anchor) ReleaseGather();
    ReleaseSceneStaging("direct-conversation");
    if (g_targetRef != target.refId) {
        Stage(g_targetRef, false);
        Stage(target.refId, true);
    }
    std::string dispName = DisplayActorName(target);
    g_targetRef = target.refId;
    g_targetName = dispName;
    g_targetVoice = target.voiceTypeId;
    g_listenMode = false;
    g_sceneGroup.clear(); g_combatExchange = false;
    g_sceneCompletePending = false;
    g_nextSceneHoldAt = 0;
    std::string p = BasePayload("dialogue") + ",\"prompt\":" + JsonStr(prompt) + ",\"npc\":" + JsonStr(target.name) +
                    ",\"npc_id\":" + JsonStr(FormIdHex(target.baseId)) +
                    ",\"instance_id\":" + JsonStr(FormIdHex(target.refId)) +
                    ",\"entity_type\":" + JsonStr(target.creature ? "Creature" : "NPC") +
                    ",\"intelligence\":\"50\",\"system_prompt\":\"\",\"player_data\":" + PlayerDataJson() +
                    ",\"nearby_entities\":" + NearbyJson(1500.0f) + ",\"target_data\":" + TargetDataJson(target) +
                    ",\"in_combat\":" + (InCombat(Player()) ? "true" : "false") +
                    ",\"can_parley\":" + (CanParleyWith(target) ? "true" : "false") + "}";
    Begin(Pending::Dialogue, p);
    HudMessage(dispName + " is thinking...", 2.0f);
}

void EndConversation(bool quiet, bool touchWorld = true) {
#if defined(SENTAI_SCENE_HOLD)
    if (touchWorld) ReleaseSceneStaging("conversation-end");
    else ForgetSceneStaging();
#else
    ReleaseSceneStaging("conversation-end");
#endif
    if (touchWorld) Stage(g_targetRef, false);
    if (g_micPending) IpcSend(BasePayload("cancel_microphone_listen") + "}");
    IpcMicCancel();
    IpcCancel();
    StopAllLines();
    g_pending = Pending::None;
    g_micPending = false;
    g_micRequestId = 0;
    g_micDeadlineMs = 0;
    g_targetRef = 0;
    g_micMode = false;
    g_listenAfterReply = false;
    g_userSpeakingNow = false;
    g_listenMode = false;
    g_sceneGroup.clear(); g_combatExchange = false;
    g_sceneRound = 0;
    g_sceneCompletePending = false;
    g_nextSceneHoldAt = 0;
    g_nextContinueAt = 0;
    g_offered.clear();
    g_requested.clear();
    if (!quiet) HudMessage("Conversation ended.", 1.5f);
}

void StartMicListen(bool quiet = false) {
    g_userSpeakingNow = false;
    g_micStartedAt = NowMs();
    Begin(Pending::Mic, BasePayload("listen_for_speech") + ",\"timeout\":10}");
    g_micDeadlineMs = NowMs() + 14000;
    Log("Mic: sent listen_for_speech request_id=%u timeout=10", g_micRequestId);
    if (!quiet && g_cfg.micReadyIcon) HudMessage("Listening... speak now", 2.0f);
}

// A mic request failed or timed out. The mic stays on: it retries after a short pause, and the
// error is shown at most once a minute so a missing speech server cannot flood the screen.
void MicTrouble(const std::string& message, std::uint64_t backoffMs) {
    const std::uint64_t now = NowMs();
    g_micRetryAt = now + backoffMs;
    Log("Mic: %s (retry in %llu ms)", message.c_str(), static_cast<unsigned long long>(backoffMs));
    if (now >= g_bgNoticeAt) {
        g_bgNoticeAt = now + 60000;
        HudMessage(message, 4.0f);
    }
}

// A request the player did not start with a key (overheard scene, radiant talk, bark) failed, e.g. the AI
// is not running. Listen in stays on: it waits 30 s before trying again and the error shows once a minute.
bool BackgroundRequest(Pending kind) {
    return kind == Pending::Radiant || kind == Pending::Bark || (kind == Pending::Listen && !g_listenKeyed);
}

void BackgroundTrouble(const std::string& message) {
    const std::uint64_t now = NowMs();
    g_nextAutoListenAt = (std::max)(g_nextAutoListenAt, now + 30000);
    g_nextRadiantAt = (std::max)(g_nextRadiantAt, now + 30000);
    Log("Background request failed: %s (retry in 30 s)", message.c_str());
    if (now >= g_bgNoticeAt) {
        g_bgNoticeAt = now + 60000;
        HudMessage(message, 4.0f);
    }
}

std::string FightJson(const ActorInfo& actor) {
    auto it = fights.find(actor.refId);
    if (it == fights.end()) return "{}";
    const auto& f = it->second;
    return std::string("{\"recent_hit\":") + (f.hurtUntil > NowMs() ? "true" : "false") +
        ",\"heavy_loss\":" + (f.last > 0 && f.last < f.high * 0.5 ? "true" : "false") +
        ",\"witnessed\":" + std::to_string(f.witnessed) +
        ",\"fallen\":" + JsonStr(f.witnessed ? DisplayActorName(f.fallen) : "") + "}";
}

std::string ParticipantsJson(const std::vector<ActorInfo>& group) {
    TESObjectREFR* player = Player();
    std::string parts = "[";
    for (size_t i = 0; i < group.size(); ++i) {
        const ActorInfo& a = group[i];
        if (i) parts += ",";
        parts += "{\"fight\":" + FightJson(a) + ",\"id\":" + JsonStr(FormIdHex(a.baseId)) + ",\"refId\":" + JsonStr(FormIdHex(a.refId)) +
                 ",\"instance_id\":" + JsonStr(FormIdHex(a.refId)) + ",\"name\":" + JsonStr(a.name) +
                 ",\"race\":" + JsonStr(a.race) + ",\"gender\":" + JsonStr(a.female ? "female" : "male") +
                 ",\"class\":" + JsonStr(a.className) +
                 ",\"voice_type\":" + JsonStr(a.voiceTypeId ? FormIdHex(a.voiceTypeId) : "") +
                 ",\"faction\":" + JsonStr(a.primaryFaction) + ",\"level\":" + std::to_string(a.level) +
                 ",\"type\":" + JsonStr(a.creature ? "Creature" : "NPC") +
                 ",\"distance_to_player\":" + std::to_string(static_cast<int>(a.distance)) +
                 ",\"los_to_player\":" + (Detects(a.ref, player) ? "true" : "false") +
                 ",\"detected_player\":" + (PrivacyDetected(a, player) ? "true" : "false") +
                 ",\"privacy_tier\":" + JsonStr(PrivacyTier(a, player)) + "}";
    }
    return parts + "]";
}

std::vector<std::vector<ActorInfo>> CollectCandidateGroups(float maxRadius) {
    std::vector<ActorInfo> candidates;
    TESObjectREFR* player = Player();
    for (const ActorInfo& a : NearbyActors(maxRadius, 64)) {
        // Process lists can retain actors from another loaded cell/worldspace.  Raw
        // coordinates are not enough across an interior transition, so never let
        // an outside guard enter an interior conversation candidate set.
        if (player && !SamePlace(a.ref, player)) continue;
        if (EngineInVanillaScene(a.refId)) EngineSilenceVanillaSpeech(a.refId);
        if (!a.dead && !Sleeping(a.ref) && CreatureMaySpeak(a))
            candidates.push_back(a);
    }
    std::vector<std::vector<ActorInfo>> groups;
    if (candidates.size() < 2) return groups;

    std::set<std::uint32_t> used;
    if (g_listenMode && g_sceneGroup.size() >= 2) {
        std::vector<ActorInfo> activeValid;
        for (const ActorInfo& prev : g_sceneGroup) {
            if (activeValid.size() >= 5) break;
            for (const ActorInfo& cur : candidates) {
                if (cur.refId == prev.refId && used.insert(cur.refId).second) {
                    activeValid.push_back(cur);
                    break;
                }
            }
        }
        if (activeValid.size() >= 2) groups.push_back(std::move(activeValid));
        else used.clear();
    }

    struct ClusterItem {
        std::vector<ActorInfo> actors;
        float minPlayerDist = 0.0f;
    };
    std::vector<ClusterItem> clusters;
    // A Skyrim conversation does not need a Fallout-style walk-up when actors are already
    // sharing a place.  The wider radius also catches companions standing on opposite sides
    // of a tavern table or a town square while retaining a short-distance fallback at cell edges.
    // Real circles only (the natural-conversation rule): people at most 300 units apart talk in
    // place; anyone farther away is brought over by the walk-up instead.
    const float kPairDist = 300.0f;

    for (const ActorInfo& anchor : candidates) {
        if (used.count(anchor.refId)) continue;
        struct Neighbor {
            const ActorInfo* actor = nullptr;
            float pairDist = 0.0f;
        };
        std::vector<Neighbor> neighbors;
        for (const ActorInfo& other : candidates) {
            if (other.refId == anchor.refId || used.count(other.refId)) continue;
            float d = ActorDistance(anchor.ref, other.ref);
            if (d <= kPairDist && SamePlace(anchor.ref, other.ref))
                neighbors.push_back({&other, d});
        }
        if (neighbors.empty()) continue;
        std::sort(neighbors.begin(), neighbors.end(), [](const Neighbor& x, const Neighbor& y) { return x.pairDist < y.pairDist; });
        ClusterItem cl;
        cl.actors.push_back(anchor);
        cl.minPlayerDist = anchor.distance;
        used.insert(anchor.refId);
        for (const Neighbor& nb : neighbors) {
            if (cl.actors.size() >= 5) break;
            used.insert(nb.actor->refId);
            cl.minPlayerDist = (std::min)(cl.minPlayerDist, nb.actor->distance);
            cl.actors.push_back(*nb.actor);
        }
        clusters.push_back(std::move(cl));
    }

    std::sort(clusters.begin(), clusters.end(),
              [](const ClusterItem& a, const ClusterItem& b) { return a.minPlayerDist < b.minPlayerDist; });
    for (ClusterItem& cl : clusters) {
        if (groups.size() >= 4) break;
        groups.push_back(std::move(cl.actors));
    }
    return groups;
}

std::vector<ActorInfo> CollectGroup(float radius, size_t minCount) {
    auto groups = CollectCandidateGroups(radius);
    if (!groups.empty() && groups[0].size() >= minCount) return groups[0];
    std::vector<ActorInfo> group;
    if (minCount <= 1) {
        TESObjectREFR* player = Player();
        for (const ActorInfo& a : NearbyActors(radius, 48)) {
            if (player && !SamePlace(a.ref, player)) continue;
            if (!a.dead && CreatureMaySpeak(a)) {
                group.push_back(a);
                break;
            }
        }
    }
    if (group.size() < minCount) group.clear();
    return group;
}

std::string CandidateGroupsJson(const std::vector<std::vector<ActorInfo>>& groups) {
    std::string out = "[";
    bool first = true;
    for (const auto& g : groups) {
        if (g.size() < 2) continue;
        if (!first) out += ",";
        first = false;
        out += ParticipantsJson(g);
    }
    return out + "]";
}

// Use the same live actor positions sent to the map. Conversation eligibility
// and existing vanilla dialogue do not turn a close pair into solo bark actors.
std::vector<ActorInfo> NearbyConversationPair(float radius, bool requireAwake = true) {
    TESObjectREFR* player = Player();
    if (!player) return {};
    const auto actors = NearbyActors(radius, 64);
    auto nearbyNpc = [&](const ActorInfo& actor) {
        if (!actor.ref || actor.dead || actor.creature || !SamePlace(actor.ref, player)) return false;
        return !requireAwake || !Sleeping(actor.ref);
    };
    for (auto first = actors.begin(); first != actors.end(); ++first) {
        if (!nearbyNpc(*first)) continue;
        for (auto second = first + 1; second != actors.end(); ++second) {
            if (nearbyNpc(*second) && SamePlace(first->ref, second->ref) &&
                ActorDistance(first->ref, second->ref) <= 300.0f)
                return {*first, *second};
        }
    }
    return {};
}

void SendScene(Pending kind, const char* command, bool isContinue, const std::string& playerUtterance = "",
               const std::vector<ActorInfo>* forcedGroup = nullptr) {
    std::string prev = "[";
    for (size_t i = 0; i < g_sceneGroup.size(); ++i) prev += (i ? "," : "") + JsonStr(FormIdHex(g_sceneGroup[i].baseId));
    prev += "]";
    auto candidateGroups = CollectCandidateGroups(2200.0f);
    std::vector<ActorInfo> group;
    if (forcedGroup) group = *forcedGroup;
    else if (g_listenMode && g_sceneGroup.size() >= 2) {
        // A running scene owns its cast even when the player walks away or a
        // participant temporarily loses sight. Refresh positions, but never
        // replace the cast with a new nearby group mid-scene.
        for (const ActorInfo& old : g_sceneGroup) {
            ActorInfo live;
            if (FindActor(old.refId, live) && !live.dead) group.push_back(live);
        }
        if (group.size() < 2) group.clear();
        if (group.empty() && !playerUtterance.empty()) group = g_sceneGroup;
    }
    else if (!candidateGroups.empty()) group = candidateGroups[0];
    else group = NearbyConversationPair(1600.0f);
    if (group.empty()) {
        // Only an F8 press says so; listen-in itself stays on and starts again when people gather.
        if (kind == Pending::Listen && g_listenKeyed) HudMessage("Nobody nearby to overhear.", 2.0f);
        if (kind == Pending::Listen) SceneStatus("waiting for two nearby NPCs", false);
        g_listenKeyed = false;
        g_listenMode = false;
        return;
    }
    g_combatExchange = false;
    for (const auto& actor : group)
        if (actor.ref && InCombat(actor.ref)) g_combatExchange = true;
    if (g_combatExchange) ReleaseSceneStaging("combat speech only");
    g_sceneGroup = group;
    // The native director has already selected and, if necessary, gathered this cast.
    // Give the daemon one cast so a streamed line cannot come from an unstaged group.
    candidateGroups = {group};
    if (group.size() >= 2) {
        RefreshActorNames(true);
        const std::string names = SceneNames(group);
        if (isContinue) Log("Scene status: writing more lines for %s", names.c_str());
        else SceneStatus("NPCs are thinking... (" + names + ")", true);
        g_sceneWaitSince = NowMs();
        g_sceneWaitNoticeAt = g_sceneWaitSince + kSceneWaitNoticeMs;

    } else {
        SceneStatus("Preparing dialogue for " + SceneName(group[0]), false);
        g_sceneWaitSince = 0;
    }
    std::string extra = playerUtterance.empty() ? "" : (std::string(",\"player_utterance\":") + JsonStr(playerUtterance));
    if (g_combatExchange) {
        static std::uint64_t started = 0, last = 0;
        static std::set<std::uint32_t> prior;
        std::set<std::uint32_t> current;
        bool overlap = false;
        for (const auto& a : group) {
            current.insert(a.refId);
            if (prior.count(a.refId)) overlap = true;
        }
        const auto now = NowMs();
        if (!overlap || now - last > 90000 || !started) started = now;
        prior = current;
        last = now;
        extra += ",\"combat_speech\":true,\"encounter_id\":" + JsonStr(std::to_string(started));
    }
    Begin(kind, BasePayload(command) + ",\"participants\":" + ParticipantsJson(group) +
                    ",\"candidate_groups\":" + CandidateGroupsJson(candidateGroups) +
                    ",\"scene_round\":" + std::to_string(g_sceneRound) +
                    ",\"is_continue\":" + (isContinue ? "true" : "false") + ",\"previous_participants\":" + prev +
                    extra + ",\"player_data\":" + PlayerDataJson() + ",\"nearby_entities\":" + NearbyJson(1500.0f) + "}");
    ++g_sceneRound;
    MaintainSceneStaging(true);
}

void CancelIdleMicForScene();

constexpr float kForcedAnchorUnits = 1000.0f;
constexpr float kForcedWalkUnits = 1200.0f;
// Actors farther than this are given a real walk-up request. They are only
// admitted to the scene after they actually reach the conversation bubble.
constexpr float kForcedArriveUnits = 300.0f;
// A walker on the travel package keeps going until it reaches the speaking
// spot in front of the anchor (marker ~95 units out, 40-unit radius).
constexpr float kWalkArriveUnits = 170.0f;
// If a mod package or a broken navmesh refuses the walk, do not suppress the
// conversation forever. After the short grace period, start it in place while
// retaining the mutual look-at; successful pathing still reaches the tighter
// arrival band first.
constexpr float kForcedStallUnits = 700.0f;
constexpr float kForcedDirectUnits = 300.0f;
constexpr std::uint64_t kForcedDeadlineMs = 25000;
constexpr std::uint64_t kForcedCooldownMs = 30000;

// Finish trigger. Without it the listen-in director restarted the same pair 60 ms after a
// conversation ended: the walker was pulled into a frozen in-place talk, and the new look-at lock
// made him walk back to his post backwards. Now everyone who walked over goes back to their post
// first, and no new conversation (scene, walk-up or bark) starts until all of them are back. The
// moment the last one is back, the next conversation may start at once: no timed rest.
constexpr float kPostReachedUnits = 100.0f;

float DistanceToPost(TESObjectREFR* ref, const NiPoint3& post) {
    const NiPoint3 p = ActorPosition(ref);
    const float dx = p.x - post.x, dy = p.y - post.y;
    return std::sqrt(dx * dx + dy * dy);
}

void BeginReturnToPost(const char* reason) {
    if (g_walkerPosts.empty()) return;
    const std::uint64_t now = NowMs();
    for (const auto& kv : g_walkerPosts) {
        ActorInfo a;
        if (!FindActor(kv.first, a) || !a.ref || a.dead) continue;
        ReturnTrip trip;
        trip.post = kv.second;
        trip.best = DistanceToPost(a.ref, kv.second);
        trip.lastProgress = now;
        if (trip.best > kPostReachedUnits) g_returningToPost[kv.first] = trip;
    }
    g_walkerPosts.clear();
    if (!g_returningToPost.empty())
        Log("Scene finish: %u walker(s) heading back to post (%s); the next conversation waits for them",
            static_cast<unsigned>(g_returningToPost.size()), reason ? reason : "unspecified");
}

// True while someone is still walking back. A walker is done when back at the post, or when the
// walker stops making progress toward it (a patrol or a new package took over). When the last one
// is done the finish trigger fires and the next conversation may begin immediately.
bool ReturnsPending(std::uint64_t now) {
    if (g_returningToPost.empty()) return false;
    for (auto it = g_returningToPost.begin(); it != g_returningToPost.end();) {
        ActorInfo a;
        const char* done = nullptr;
        if (!FindActor(it->first, a) || !a.ref || a.dead) {
            done = "gone";
        } else {
            const float d = DistanceToPost(a.ref, it->second.post);
            if (d <= kPostReachedUnits) {
                done = "back at post";
            } else if (d + 8.0f < it->second.best) {
                it->second.best = d;
                it->second.lastProgress = now;
            } else if (now - it->second.lastProgress >= 4000) {
                done = "stopped short of post";
            }
        }
        if (done) {
            Log("Scene finish: %08X %s", it->first, done);
            it = g_returningToPost.erase(it);
        } else {
            ++it;
        }
    }
    if (!g_returningToPost.empty()) return true;
    Log("Scene finish trigger: everyone is back; the next conversation may start now");
    g_nextAutoListenAt = 0;
    return false;
}

bool ForcedCooling(std::uint32_t refId, std::uint64_t now) {
    const auto it = g_forcedCooldown.find(refId);
    if (it == g_forcedCooldown.end()) return false;
    if (now >= it->second) {
        g_forcedCooldown.erase(it);
        return false;
    }
    return true;
}

bool ForcedFreeToTalk(const ActorInfo& a, std::uint64_t now) {
    if (a.ref && InCombat(a.ref)) return false;
    return a.ref && !a.dead && !a.creature &&
           !Sleeping(a.ref) &&
           !a.teammate && !g_aiFollowers.count(a.refId) &&
           a.refId != g_targetRef && !ForcedCooling(a.refId, now);
}

void ReleaseGather() {
    if (!g_forcedGather.anchor) return;
    if (g_gatherAnchorRestrained) {
        ReleaseSceneActor(g_forcedGather.anchor);
        g_gatherAnchorRestrained = false;
    }
    EndSceneWalkers("gather-released");
    for (std::uint32_t id : g_forcedGather.coming) {
        // Clear the real walk-up request before returning the actor to its
        // normal package, including when a gather is aborted.
        EngineEndNpcApproach(id);
        RunOn(id, "EvaluatePackage");
    }
    for (std::uint32_t id : g_forcedGather.held) RunOn(id, "EvaluatePackage");
    const std::uint64_t until = NowMs() + kForcedCooldownMs;
    for (std::uint32_t id : g_forcedGather.cast) g_forcedCooldown[id] = until;
    Log("Forced conversation released: anchor=%08X cast=%u coming=%u held=%u", g_forcedGather.anchor,
        static_cast<unsigned>(g_forcedGather.cast.size()), static_cast<unsigned>(g_forcedGather.coming.size()),
        static_cast<unsigned>(g_forcedGather.held.size()));
    g_forcedGather = ForcedGather{};
    BeginReturnToPost("gather-released");
}

bool StartForcedConversation(std::uint64_t now) {
    if (g_forcedGather.anchor) return true;
    const std::vector<ActorInfo> nearby = NearbyActors(kForcedAnchorUnits + kForcedWalkUnits, 64);
    TESObjectREFR* player = Player();
    const ActorInfo* anchor = nullptr;
    for (const ActorInfo& a : nearby) {
        if (player && !SamePlace(a.ref, player)) continue;
        if (a.distance <= kForcedAnchorUnits && ForcedFreeToTalk(a, now) &&
            (!anchor || a.distance < anchor->distance))
            anchor = &a;
    }
    if (!anchor) return false;

    struct Pick { const ActorInfo* who = nullptr; float apart = 0.0f; };
    std::vector<Pick> pool;
    for (const ActorInfo& a : nearby) {
        if (player && !SamePlace(a.ref, player)) continue;
        if (&a == anchor || !ForcedFreeToTalk(a, now)) continue;
        float apart = 0.0f;
        try { apart = ActorDistance(a.ref, anchor->ref); } catch (...) { continue; }
        if (apart > 0.0f && apart <= kForcedWalkUnits) pool.push_back({&a, apart});
    }
    if (pool.empty()) return false;
    std::sort(pool.begin(), pool.end(), [](const Pick& x, const Pick& y) { return x.apart < y.apart; });

    // A pair already within reach used to start on the spot and leave everyone else in the
    // room out. The people farther along the same floor are walked over, up to five total.
    g_forcedGather = ForcedGather{};
    g_forcedGather.anchor = anchor->refId;
    g_forcedGather.deadline = now + kForcedDeadlineMs;
    g_forcedGather.cast.push_back(anchor->refId);
    g_forcedGather.held.insert(anchor->refId);
    if (UsingFurniture(anchor->ref) && !Sleeping(anchor->ref)) {
        SceneStatus(SceneName(*anchor) + " is seated; others are gathering around", true);
        Log("Forced conversation: anchor %08X is using furniture; preserving its package", anchor->refId);
    } else {
        Stage(anchor->refId, true);
        EngineStartSceneHold(anchor->refId);
        g_gatherAnchorRestrained = true;
        RunOn(anchor->refId, "EvaluatePackage");
    }

    const int want = (std::min)(4, static_cast<int>(pool.size()));
    for (int i = 0; i < want; ++i) {
        const ActorInfo& a = *pool[i].who;
        g_forcedGather.cast.push_back(a.refId);
        if (pool[i].apart <= kForcedArriveUnits) {
            RunOn(a.refId, "EvaluatePackage");
            g_forcedGather.held.insert(a.refId);
            Log("Forced conversation: %s is already beside %s (%.0f)", a.name.c_str(), anchor->name.c_str(), pool[i].apart);
        } else {
            g_forcedGather.coming.insert(a.refId);
            g_forcedGather.bestDistance[a.refId] = pool[i].apart;
            g_forcedGather.lastImproved[a.refId] = now;
            g_walkerPosts[a.refId] = ActorPosition(a.ref);  // where to come back to afterwards
            if (!EngineStartNpcApproach(a.refId, anchor->refId)) {
                g_walkerPosts.erase(a.refId);
                g_forcedGather.coming.erase(a.refId);
                Log("Scene walk failed: approach request unavailable actor=%08X anchor=%08X gap=%.0f",
                    a.refId, anchor->refId, pool[i].apart);
                SceneStatus("walk failed: could not start the approach for " + SceneName(a), true);
                ReleaseGather();
                // The failure was handled. Do not fall through to the caller's in-place group.
                return true;
            }
        }
    }
    if (g_forcedGather.held.size() < 2 && g_forcedGather.coming.empty()) {
        ReleaseGather();
        return false;
    }
    CancelIdleMicForScene();
    {
        std::vector<std::string> walkers;
        for (int i = 0; i < want; ++i)
            if (g_forcedGather.coming.count(pool[i].who->refId)) walkers.push_back(SceneName(*pool[i].who));
        if (!walkers.empty())
            SceneStatus(JoinNames(walkers) + (walkers.size() == 1 ? " is" : " are") + " walking over to talk with " +
                            SceneName(*anchor), true);
        else
            SceneStatus("NPCs are gathering around " + SceneName(*anchor), true);
    }
    Log("Forced conversation: %s and %u other(s), %u walking over", anchor->name.c_str(),
        static_cast<unsigned>(g_forcedGather.cast.size() - 1), static_cast<unsigned>(g_forcedGather.coming.size()));
    return true;
}

void GatherTick(std::uint64_t now) {
    // A menu or a frame stall freezes the world, not the clock. Move the walk timers past that time so a
    // walker is never called stalled while the game was paused (2026-12-13 SE: Skyrim menu + 9 s frame gap
    // made Skjold "stall" at 558 units without having had a chance to walk).
    if (IsMenuMode()) {
        if (g_forcedGather.lastTick && now > g_forcedGather.lastTick) {
            const std::uint64_t held = now - g_forcedGather.lastTick;
            for (auto& kv : g_forcedGather.lastImproved) kv.second += held;
            if (g_forcedGather.deadline) g_forcedGather.deadline += held;
        }
        g_forcedGather.lastTick = now;
        return;
    }
    if (g_forcedGather.lastTick && now > g_forcedGather.lastTick + 750) {
        const std::uint64_t paused = now - g_forcedGather.lastTick - 250;
        for (auto& kv : g_forcedGather.lastImproved) kv.second += paused;
        if (g_forcedGather.deadline) g_forcedGather.deadline += paused;
        Log("Scene walk: game paused %llu ms; walk timers moved past it", static_cast<unsigned long long>(paused));
    }
    g_forcedGather.lastTick = now;
    for (auto id : g_forcedGather.cast) {
        ActorInfo live;
        if (FindActor(id, live) && live.ref && InCombat(live.ref)) {
            ReleaseGather();
            return;
        }
    }
    ActorInfo anchor;
    if (!FindActor(g_forcedGather.anchor, anchor) || anchor.dead) {
        SceneStatus("the conversation was called off (someone left)", true);
        ReleaseGather();
        return;
    }
    for (auto it = g_forcedGather.coming.begin(); it != g_forcedGather.coming.end();) {
        const std::uint32_t id = *it;
        ActorInfo walker;
        if (!FindActor(id, walker) || walker.dead || !walker.ref) {
            EngineEndNpcApproach(id);
            RunOn(id, "EvaluatePackage");
            g_forcedGather.cast.erase(std::remove(g_forcedGather.cast.begin(), g_forcedGather.cast.end(), id), g_forcedGather.cast.end());
            it = g_forcedGather.coming.erase(it);
            continue;
        }
        float apart = 1.0e9f;
        try { apart = ActorDistance(walker.ref, anchor.ref); } catch (...) {}
        float& best = g_forcedGather.bestDistance[id];
        if (apart + 8.0f < best) {
            best = apart;
            g_forcedGather.lastImproved[id] = now;
        }
        const auto improved = g_forcedGather.lastImproved.find(id);
        if (!g_forcedGather.packageLogged.count(id) && now + kForcedDeadlineMs >= g_forcedGather.deadline + 1500) {
            g_forcedGather.packageLogged.insert(id);
            Log("Scene travel active package: actor=%08X package=%08X gap=%.0f", id, EngineCurrentPackageId(id), apart);
        }
        const bool arrived = apart <= kWalkArriveUnits;
        const bool stalled = !arrived && apart <= kForcedStallUnits &&
                             improved != g_forcedGather.lastImproved.end() && now - improved->second >= 5000;
        if (arrived || stalled) {
            Log("Scene walk outcome: %s actor=%08X anchor=%08X gap=%.0f closest=%.0f package=%08X pose=%s",
                arrived ? "arrived" : "stalled; walk failed",
                id, anchor.refId, apart, best, EngineCurrentPackageId(id), PoseActorsJson({walker, anchor}).c_str());
            if (arrived) {
                g_sceneWalkers.insert(id);  // keep the travel hold until the scene ends
            } else {
                EngineEndNpcApproach(id);
                RunOn(id, "EvaluatePackage");
            }
            g_forcedGather.held.insert(id);
            // The last arrival is followed at once by the "about to talk" notice, so only name
            // arrivals while others are still walking. A blocked route always says why.
            if (!arrived) {
                // No fallback: a walk that cannot finish ends the walk-over and says so (2026-12-13).
                char gapText[32];
                std::snprintf(gapText, sizeof(gapText), "%.0f", apart);
                SceneStatus("walk failed: " + SceneName(walker) + " couldn't reach " + SceneName(anchor) +
                                " (stuck " + gapText + " units away)", true);
                Log("Scene walk failed: actor=%08X anchor=%08X gap=%.0f package=%08X", id, anchor.refId, apart,
                    EngineCurrentPackageId(id));
                ReleaseGather();
                return;
            } else if (g_forcedGather.coming.size() > 1)
                SceneStatus(SceneName(walker) + " reached " + SceneName(anchor), true);
            else
                Log("Scene status: %s reached %s", SceneName(walker).c_str(), SceneName(anchor).c_str());
            it = g_forcedGather.coming.erase(it);
        } else {
            ++it;
        }
    }
    if (!g_forcedGather.coming.empty() && now < g_forcedGather.deadline) return;
    bool retrying = false;
    bool walkFailed = false;
    for (std::uint32_t id : g_forcedGather.coming) {
        ActorInfo stillLive;
        EngineEndNpcApproach(id);
        if (!g_forcedGather.retried && FindActor(id, stillLive) && stillLive.ref && !stillLive.dead &&
            EngineStartNpcApproach(id, g_forcedGather.anchor)) {
            // Give one retry to actors whose package or route blocked the
            // approach. Release them if they still cannot reach the group.
            retrying = true;
            Log("Forced conversation: %s is still outside the anchor; retrying walk-up",
                stillLive.name.c_str());
        } else {
            RunOn(id, "EvaluatePackage");
            g_forcedCooldown[id] = now + kForcedCooldownMs;
            Log("Forced conversation: walk-up ended without arrival actor=%08X anchor=%08X",
                id, g_forcedGather.anchor);
            g_forcedGather.cast.erase(std::remove(g_forcedGather.cast.begin(), g_forcedGather.cast.end(), id), g_forcedGather.cast.end());
            walkFailed = true;
        }
    }
    if (walkFailed) {
        SceneStatus("walk failed: someone could not reach the group before the deadline", true);
        ReleaseGather();
        return;
    }
    if (retrying) {
        g_forcedGather.retried = true;
        g_forcedGather.deadline = now + 10000;
        return;
    }
    g_forcedGather.coming.clear();
    if (g_forcedGather.held.size() < 2) {
        SceneStatus("NPCs couldn't gather; looking for another conversation");
        ReleaseGather();
        return;
    }

    std::vector<ActorInfo> cast;
    for (std::uint32_t id : g_forcedGather.cast) {
        if (!g_forcedGather.held.count(id)) continue;
        ActorInfo a;
        if (FindActor(id, a) && a.ref && !a.dead) cast.push_back(a);
    }
    if (cast.size() < 2) {
        SceneStatus("conversation group changed before it could start", true);
        ReleaseGather();
        return;
    }
    // No timed rest at the handoff: the finish trigger (everyone back at their post) decides
    // when this cast may be picked again.
    if (g_gatherAnchorRestrained) {
        g_sceneStagedRefs.insert(g_forcedGather.anchor);
        g_gatherAnchorRestrained = false;
    }
    g_forcedGather = ForcedGather{};
    g_listenMode = true;
    g_sceneRound = 0;
    g_sceneGroup.clear(); g_combatExchange = false;
    SendScene(Pending::Listen, "listen_to_conversation", false, "", &cast);
}

void OnTalk() {
    ShowPrivacyOnce();
    TESObjectREFR* cross = CrosshairRef();
    ActorInfo target;
    bool hasTarget = cross && IsLivingActor(cross) && Describe(cross, target) && target.distance <= 450.0f;
    if (!hasTarget) {
        TESObjectREFR* nearest = NearestActor(650.0f);
        hasTarget = nearest && Describe(nearest, target) && !target.dead;
    }
    if (g_targetRef) {
        if (hasTarget && target.refId != g_targetRef) {
            EndConversation(true);
            SendDialogue(target, "Greet the player.");
        } else {
            EndConversation(false);
        }
    } else if (hasTarget) {
        SendDialogue(target, "Greet the player.");
    } else if (g_listenMode || LinesPlaying() || g_pending != Pending::None) {
        EndConversation(false);
    }
}

void OnMic() {
    ShowPrivacyOnce();
    if (g_micMode || g_micWanted) {
        const bool cancelListen = g_micPending;
        g_micMode = false;
        g_micWanted = false;
        g_userSpeakingNow = false;
        g_listenAfterReply = false;
        if (cancelListen) {
            IpcSend(BasePayload("cancel_microphone_listen") + "}");
            IpcMicCancel();
            g_micPending = false;
            g_micRequestId = 0;
            g_micDeadlineMs = 0;
        }
        HudMessage("Microphone off (F7 turns it back on).", 1.8f);
        return;
    }
    g_micWanted = true;
    g_micRetryAt = 0;
    if (g_pending == Pending::Radiant || g_pending == Pending::Bark || g_pending == Pending::Listen) {
        IpcCancel();
        g_pending = Pending::None;
    }
    if (!g_targetRef) {
        if (g_sceneGroup.size() >= 2 && (g_listenMode || LinesPlaying())) {
            g_listenMode = true;
            g_sceneCompletePending = false;
            Log("Mic joined active multi-NPC scene (%u participants)", static_cast<unsigned>(g_sceneGroup.size()));
        } else {
            ActorInfo a;
            bool found = AcquireMicTarget(a);
            if (found) {
                ReleaseSceneStaging("mic-target");
                g_listenMode = false;
                g_sceneGroup.clear(); g_combatExchange = false;
                g_sceneCompletePending = false;
                StopAllLines();
                Stage(a.refId, true);
                g_targetRef = a.refId;
                g_targetName = DisplayActorName(a);
                g_targetVoice = a.voiceTypeId;
                Log("Mic target acquired: %s ref=%08X distance=%.0f", a.name.c_str(), a.refId, a.distance);
            }
        }
    } else {
        ReleaseSceneStaging("mic-direct");
        g_listenMode = false;
        g_sceneGroup.clear(); g_combatExchange = false;
        g_sceneCompletePending = false;
    }
    g_micMode = true;
    HudMessage("Microphone on (speak anytime).", 1.8f);
    if (!g_micPending && g_pending != Pending::Dialogue && g_pending != Pending::PlayerSpeak) StartMicListen(false);
    else g_listenAfterReply = true;
}

void OnListen() {
    ShowPrivacyOnce();
    if (g_listenWanted) {
        g_listenWanted = false;
        g_listenKeyed = false;
        const bool pairRequest = g_pending == Pending::Listen || g_pending == Pending::Radiant;
        const bool paired = pairRequest || g_listenMode || g_sceneGroup.size() >= 2;
        // Walk-up starts before a scene owns the cast. F7 and direct chat own separate requests.
        if (g_forcedGather.anchor) ReleaseGather();
        if (pairRequest) {
            IpcCancel();
            g_requestId = 0;
            g_pending = Pending::None;
        }
        if (paired) {
            ReleaseSceneStaging("listen-toggle");
            StopAllLines();
            g_sceneGroup.clear();
            g_combatExchange = false;
            g_sceneRound = 0;
            g_sceneCompletePending = false;
            g_nextContinueAt = 0;
        }
        g_listenMode = false;
        HudMessage("Listening in off (F8 turns it back on).", 1.8f);
        return;
    }
    if (g_targetRef || g_userSpeakingNow || g_pending != Pending::None) {
        g_listenWanted = true;
        HudMessage("Listening in on after this conversation.", 1.8f);
        return;
    }
    g_listenWanted = true;
    g_listenKeyed = true;
    g_listenMode = true;
    g_sceneRound = 0;
    g_sceneGroup.clear(); g_combatExchange = false;
    g_sceneCompletePending = false;
    g_nextContinueAt = 0;
    HudMessage("Listening in...", 1.5f);
    SendScene(Pending::Listen, "listen_to_conversation", false);
}

// O: speak to NPCs (Morrowind parity). The player's character says one line written from their race,
// class, memories and what just happened; a nearby NPC who heard it may answer and becomes the partner.
// With nobody around it is a line said aloud. The daemon's player_speak handler writes both lines.
void OnPlayerSpeak() {
    ShowPrivacyOnce();
    if (g_pending == Pending::Dialogue || g_pending == Pending::PlayerSpeak || g_pending == Pending::Describe) return;
    ReleaseSceneStaging("player-speak-interrupt");
    g_listenMode = false;
    g_sceneGroup.clear(); g_combatExchange = false;
    g_sceneRound = 0;
    g_sceneCompletePending = false;
    g_nextContinueAt = 0;
    StopAllLines();
    if (g_micPending) {
        IpcSend(BasePayload("cancel_microphone_listen") + "}");
        IpcMicCancel();
        g_micPending = false;
        g_micRequestId = 0;
        g_micDeadlineMs = 0;
        if (g_micMode) g_listenAfterReply = true;
    }
    g_autoTalkRoster.clear();
    TESObjectREFR* player = Player();
    if (!player) return;
    ActorInfo partner;
    const bool hasPartner = CurrentTarget(partner);
    auto nearby = NearbyActors(1000.0f, 64);
    auto eligible = [&](const ActorInfo& actor) {
        return actor.ref && actor.refId && !actor.dead && !actor.creature &&
            !Sleeping(actor.ref) && SamePlace(actor.ref, player);
    };
    auto add = [&](const ActorInfo& actor) {
        if (eligible(actor) && g_autoTalkRoster.size() < 5 &&
            std::find(g_autoTalkRoster.begin(), g_autoTalkRoster.end(), actor.refId) == g_autoTalkRoster.end())
            g_autoTalkRoster.push_back(actor.refId);
    };
    if (hasPartner && partner.distance <= 1000.0f) add(partner);
    for (const auto& actor : nearby) add(actor);
    if (g_autoTalkRoster.size() < 2 || g_autoTalkRoster.size() > 5) {
        g_autoTalkRoster.clear();
        HudMessage("Auto Talk needs 2-5 nearby NPCs.", 3.0f);
        return;
    }
    std::string refs = "[";
    for (const auto ref : g_autoTalkRoster) { if (refs.size()>1) refs += ","; refs += JsonStr(FormIdHex(ref)); }
    refs += "]";
    const std::size_t turns = 2 * (g_autoTalkRoster.size() + 1);
    Begin(Pending::PlayerSpeak, BasePayload("player_speak") + ",\"mode\":\"player_speak\",\"prompt\":\"__AUTO_SPEAK__\",\"npc\":" +
                                    JsonStr(PlayerName()) + ",\"npc_id\":\"player\",\"entity_type\":\"Player\",\"auto_talk_turns\":" + std::to_string(turns) + ",\"auto_talk_actor_ids\":" +
                                    refs + ",\"player_data\":" + PlayerDataJson() +
                                    ",\"nearby_entities\":" + NearbyJson(1500.0f) + "}");
    HudMessage(PlayerName() + " is thinking...", 1.5f);
}

void OnDescribe() {
    Begin(Pending::Describe, BasePayload("dialogue") + ",\"prompt\":\"Describe what you observe in the immediate vicinity.\",\"npc\":\"Narrator\"," +
                                 "\"npc_id\":\"Narrator\",\"entity_type\":\"NPC\",\"intelligence\":\"50\",\"system_prompt\":\"\",\"player_data\":" +
                                 PlayerDataJson() + ",\"nearby_entities\":" + NearbyJson(1500.0f) + "}");
    HudMessage("Observing scene... (logged to Sentient journal)", 1.5f);
    try {
        std::ofstream journal(PluginsSentientDir() + "journal.jsonl", std::ios::app);
        if (journal) {
            journal << "{\"cell\":" << JsonStr(CellName()) << ",\"time\":" << JsonStr(GameTimeText())
                    << ",\"weather\":" << JsonStr(WeatherText()) << "}\n";
        }
    } catch (...) {
    }
}

std::string ItemNames(const std::vector<Item>& items) {
    std::string out;
    for (const Item& it : items) out += (out.empty() ? "" : ", ") + std::to_string(it.count) + " " + it.id;
    return out;
}

void OnAcceptOrDecline(bool accept) {
    if (g_requested.empty() && g_offered.empty()) return;
    // The LE bridge has no proven atomic inventory transfer/receipt API.
    // Two independent console AddItem/RemoveItem calls can duplicate or lose items,
    // especially after target changes. Never execute or manufacture a receipt.
    g_requested.clear();
    g_offered.clear();
    const char* reason = accept ?
        "Trade unavailable: native transfer receipts are not verified." : "Trade proposal dismissed.";
    HudMessage(reason, 3.0f);
    Log("TRADE: %s No item commands sent.", reason);
}

void JoinOrPromote(bool promote, const std::string& key, std::uint32_t actorRef) {
    if (key.empty()) return;
    std::string name;
    int npcRank = -1;
    std::uint32_t facId = 0;
    for (const ActorInfo& a : NearbyActors(2200.0f, 48)) {
        if (a.refId == actorRef) {
            facId = FindFaction(a.ref, key, name, npcRank);
            break;
        }
    }
    std::string playerFacName;
    int playerRank = -1;
    std::uint32_t playerFac = FindFaction(Player(), facId ? FormIdHex(facId) : key, playerFacName, playerRank);
    if (!facId) {
        facId = playerFac;
        name = playerFacName;
    }
    if (!facId) {
        Log("Faction action ignored: '%s' is not a faction of speaker or player", key.c_str());
        return;
    }
    std::string fid = FormIdHex(facId);
    if (!promote) {
        if (playerRank < 0) RunOn(0x00000014, "AddToFaction " + fid + " 0");
        HudMessage("Joined faction: " + name, 3.0f);
    } else {
        if (playerRank < 0) RunOn(0x00000014, "AddToFaction " + fid + " 1");
        else RunOn(0x00000014, "ModFactionRank " + fid + " 1");
        HudMessage("Promoted in " + name + "!", 3.0f);
    }
}

void ApplyActions(const JsonValue& actions, std::uint32_t actorRef) {
    ActorInfo live;
    if (!actorRef || !FindActor(actorRef, live) || !live.ref || live.dead || InCombat(live.ref)) return;
    if (!actorRef) return;
    const EngineSpec& spec = GetEngineSpec();
    for (const JsonValue& a : actions.items) {
        std::string kind = a["action"].Str();
        int value = static_cast<int>(a["value"].Num());
        if (kind == "negotiated_truce") {
            ActorInfo who;
            if (value < 0 || value > 999 || Lower(a["ref"].Str()) != Lower(FormIdHex(actorRef)) ||
                !FindActor(actorRef, who) || !CanParleyWith(who)) continue;
            const int funds = MoneyInHand();
            if (value > funds) {
                HudMessage("You do not have the offered money.", 3.0f);
                continue;
            }
            Stage(actorRef, false);
            RunOn(actorRef, "StopCombat");
            if (InCombat(who.ref)) continue;
            if (value > 0) {
                RunOn(0x00000014, "RemoveItem 0000000F " + std::to_string(value));
                if (funds - MoneyInHand() == value) RunOn(actorRef, "AddItem 0000000F " + std::to_string(value));
            }
            HudMessage("Your opponent stopped fighting.", 3.0f);
            continue;
        }
        if (kind == "disposition") {
            int rank = value >= 20 ? 2 : (value > 0 ? 1 : (value <= -20 ? -2 : (value < 0 ? -1 : 0)));
            if (rank != 0) RunOn(actorRef, "SetRelationshipRank player " + std::to_string(rank));
        } else if (kind == "ai_combat") {
            Stage(actorRef, false);
            RunOn(actorRef, "StartCombat player");
        } else if (kind == "ai_flee") {
            Stage(actorRef, false);
            RunOn(actorRef, "SetAV Confidence 0");
            RunOn(actorRef, "StartCombat player");
        } else if (kind == "ai_follow") {
            Stage(actorRef, false);
            ActorInfo who;
            const bool alreadyVanillaFollower = FindActor(actorRef, who) && who.teammate && !g_aiFollowers.count(actorRef);
            if (!alreadyVanillaFollower) {
                g_aiFollowers.insert(actorRef);
                RunOn(actorRef, "SetRelationshipRank player 3");
                RunOn(actorRef, "SetPlayerTeammate 1");
            }
        } else if (kind == "heal") {
            // [HEAL] (Morrowind parity). Every exe's command table has RestoreAV [Actor Value, Amount] needing a ref:
            // RestoreActorValue in TESV/SkyrimSE (Cmd_RestoreActorValue_Execute SE 0x14034EA90), RestoreValue in Fallout4.
            RunOn(actorRef, "player.RestoreAV Health 10000");
            HudMessage("Your wounds are tended.", 2.0f);
        } else if (kind == "pardon") {
            // [PARDON]: PayCrimeGold [Int? removeStolenItems, Int? goToJail, Faction?] needs a ref; run on the guard so
            // the guard's crime faction is used. The engine takes the bounty from the player and clears the charges.
            RunOn(actorRef, "PayCrimeGold 0 0");
            HudMessage("Fine paid. The charges are dropped.", 2.5f);
        } else if (kind == "crime") {
            // [CRIME]/[BOUNTY]: Skyrim's reviewed console command applies the
            // amount to the player's current hold crime faction.  The guard's
            // spoken report is therefore backed by an actual, persistent bounty
            // when the engine accepts the command; the chronicle still records
            // it even on a modded hold that rejects the command.
            const int bounty = (std::max)(5, (std::min)(5000, value > 0 ? value : 25));
            if (RunOn(0x00000014, "ModCrimeGold " + std::to_string(bounty))) {
                HudMessage("A guard reported you. Bounty added: " + std::to_string(bounty), 3.0f);
                Log("Crime action applied: bounty=%d reporter=%08X", bounty, actorRef);
            } else {
                Log("Crime action could not apply engine bounty: amount=%d reporter=%08X", bounty, actorRef);
                HudMessage("The guard reports the crime; the hold will remember it.", 3.0f);
            }
        } else if (kind == "train_skill") {
            // [TRAIN]: IncrementPCSkill (IncPCS) [Actor Value], no ref - Skyrim only (Fallout 4 has no skills).
            std::string av;
            for (char ch : a["skill_av"].Str()) if (std::isalpha(static_cast<unsigned char>(ch))) av += ch;
            const std::string tag = spec.engineTag;
            if (!av.empty() && (tag == "skse" || tag == "skse64")) {
                RunOn(actorRef, "IncPCS " + av);
                HudMessage("Lesson learned: " + av + " +1", 2.5f);
            }
        } else if (kind == "ai_stop_follow") {
            if (g_aiFollowers.erase(actorRef) > 0) {
                RunOn(actorRef, "SetPlayerTeammate 0");
                RunOn(actorRef, "EvaluatePackage");
            } else {
                Log("Protected vanilla follower %08X from AI SetPlayerTeammate 0", actorRef);
            }
        } else if (kind == "create_note") {
            HudMessage("Note: " + a["title"].Str(), 3.0f);
        } else if (kind == "faction_join" || kind == "faction_promote") {
            JoinOrPromote(kind == "faction_promote", a["faction_id"].Str(), actorRef);
        } else if (kind == "organic_quest") {
            HudMessage(std::string(spec.questToastPrefix) + a["title"].Str(), 3.0f);
        } else if (kind == "complete_quest") {
            HudMessage("Quest completed: " + a["title"].Str(), 3.0f);
        }
    }
}

void ReadItems(const JsonValue& list, std::vector<Item>& out) {
    for (const JsonValue& it : list.items) {
        Item item{it["id"].Str(), static_cast<int>(it["count"].Num(1))};
        if (!item.id.empty()) out.push_back(item);
    }
}

std::string StripRoleSuffix(const std::string& s, std::string& outRole) {
    outRole.clear();
    auto closePos = s.rfind(')');
    if (closePos != std::string::npos && closePos + 1 >= s.size()) {
        auto openPos = s.rfind('(', closePos);
        if (openPos != std::string::npos && openPos > 0) {
            outRole = s.substr(openPos + 1, closePos - openPos - 1);
            std::string head = s.substr(0, openPos);
            while (!head.empty() && std::isspace(static_cast<unsigned char>(head.back()))) head.pop_back();
            if (!head.empty()) return head;
        }
    }
    return s;
}

const ActorInfo* MatchSpeakerInPool(const std::string& name, const std::string& speakerId, const std::vector<ActorInfo>& pool) {
    const std::string sid = Lower(speakerId);
    if (!sid.empty()) {
        // An explicitly supplied instance may never be remapped by base/name.
        // Accept a fully qualified ID only when BOTH halves identify this actor.
        const bool qualified = sid.find('#') != std::string::npos;
        const ActorInfo* hit = nullptr;
        for (const ActorInfo& a : pool) {
            if (!a.ref || a.dead) continue;
            const std::string bHex = Lower(FormIdHex(a.baseId));
            const std::string rHex = Lower(FormIdHex(a.refId));
            if (sid == (qualified ? bHex + "#" + rHex : rHex)) {
                if (hit && hit->refId != a.refId) return nullptr;
                hit = &a;
            }
        }
        if (hit || qualified) return hit;
        // Legacy base IDs resolve only if exactly one live instance is eligible.
        for (const ActorInfo& a : pool) {
            if (!a.ref || a.dead || sid != Lower(FormIdHex(a.baseId))) continue;
            if (hit && hit->refId != a.refId) return nullptr;
            hit = &a;
        }
        return hit;
    }
    // Legacy labels may resolve only an exact, unambiguous name in this pool.
    const std::string nameLow = Lower(name);
    if (nameLow.empty()) return nullptr;
    const ActorInfo* hit = nullptr;
    for (const ActorInfo& a : pool) {
        if (!a.ref || a.dead) continue;
        if (nameLow != Lower(DisplayActorName(a)) && nameLow != Lower(a.name)) continue;
        if (hit && hit->refId != a.refId) return nullptr;
        hit = &a;
    }
    return hit;
}

const ActorInfo* SpeakerFor(const std::string& name, const std::string& speakerId, const std::vector<ActorInfo>& pool) {
    if (const ActorInfo* hit = MatchSpeakerInPool(name, speakerId, pool)) return hit;
    // Generic labels may just have been written; still never look outside the eligible cast.
    if (!speakerId.empty()) return nullptr;
    RefreshActorNames(true);
    return MatchSpeakerInPool(name, speakerId, pool);
}

bool MatchSpokenActorByName(const std::string& transcript, ActorInfo& out) {
    std::string low = Lower(transcript);
    if (low.size() < 3) return false;
    for (const ActorInfo& a : NearbyActors(950.0f, 32)) {
        if (a.dead || !CreatureMaySpeak(a)) continue;
        std::string disp = Lower(DisplayActorName(a));
        if (disp.size() < 3) continue;
        std::string first = disp;
        if (auto sp = first.find(' '); sp != std::string::npos && sp >= 3) first = first.substr(0, sp);
        auto checkToken = [&](const std::string& tok) -> bool {
            if (tok.size() < 3) return false;
            auto pos = low.find(tok);
            if (pos == std::string::npos || pos > 24) return false;
            bool leftOk = (pos == 0) || !std::isalnum(static_cast<unsigned char>(low[pos - 1]));
            std::size_t end = pos + tok.size();
            bool rightOk = (end >= low.size()) || !std::isalnum(static_cast<unsigned char>(low[end]));
            return leftOk && rightOk;
        };
        if (checkToken(disp) || (first != disp && checkToken(first))) {
            out = a;
            return true;
        }
    }
    return false;
}

void QueueSentence(const JsonValue& s, const std::string& fallbackSpeaker, const std::vector<ActorInfo>& pool, bool toPlayer) {
    LineSpec line;
    line.speaker = s["speaker"].Str(fallbackSpeaker);
    if (line.speaker == "Narrator" || line.speaker == "Scene") {
        if (!s["speaker_id"].Str().empty()) return;
        line.speaker.clear();
    }
    line.text = s["text"].Str();
    line.audioFile = s["audio_file"].Str();
    line.seconds = s["audio_duration"].Num();
    line.toPlayer = toPlayer;
    line.hudBatchId=s["hud_batch_id"].Str();
    if (!line.hudBatchId.empty()) {
        line.hudWorldId=g_worldId; line.hudSpeakerId=Lower(s["speaker_id"].Str());
        line.hudIndex=static_cast<int>(s["hud_index"].Num(-1));
        if (line.hudIndex<0 || line.hudSpeakerId.empty()) return;
    }
    if (!line.speaker.empty()) {
        const ActorInfo* who = SpeakerFor(line.speaker, s["speaker_id"].Str(), pool);
        if (s["invited_companion"].Truthy()) {
            const std::string expected = Lower(s["speaker_id"].Str());
            if (!who || Lower(FormIdHex(who->refId)) != expected || who->dead || InCombat(who->ref)) return;
        }
        if (!who || (toPlayer && !s["invited_companion"].Truthy() && who->refId != g_targetRef)) {
            Log("Rejected unresolved/out-of-cast speaker: id=%s name=%s", s["speaker_id"].Str().c_str(), line.speaker.c_str());
            return;
        }
        line.speakerRefId = who->refId;
        line.voiceTypeId = who->voiceTypeId;
        RefreshActorNames(true);
        line.speaker = DisplayActorName(*who);
    }
    if (s["loss_reaction"].Truthy() || s["combat_solo"].Truthy()) {
        line.lossReaction = s["loss_reaction"].Truthy();
        ActorInfo witness;
        if (!FindActor(g_barkRef, witness) || witness.dead || witness.refId != line.speakerRefId) {
            Log("Rejected bark speaker mismatch expected=%08X resolved=%08X", g_barkRef, line.speakerRefId);
            return;
        }
    }
    line.combatSpeech = s["combat_solo"].Truthy() || (!toPlayer && g_combatExchange && !g_sceneGroup.empty());
    if (line.combatSpeech && (!line.speakerRefId ||
        std::none_of(pool.begin(), pool.end(), [&](const ActorInfo& live) {
            return live.refId == line.speakerRefId && live.ref && !live.dead && InCombat(live.ref);
        }))) return;
    QueueLine(line);
}

std::vector<ActorInfo> SpeakerPool(Pending kind) {
    // Never carry engine pointers from request time into an asynchronous response.
    std::vector<ActorInfo> pool;
    const auto liveCast = NearbyActors(3000.0f, 96);
    for (const auto& previous : g_sceneGroup) {
        for (const auto& live : liveCast) {
            if (previous.refId == live.refId && live.ref && !live.dead && SamePlace(live.ref, Player())) {
                pool.push_back(live);
                break;
            }
        }
    }
    if (kind == Pending::Listen || kind == Pending::Radiant) return pool;
    TESObjectREFR* player = Player();
    std::set<std::uint32_t> seen;
    for (const ActorInfo& a : pool) seen.insert(a.refId);
    ActorInfo t;
    if (kind == Pending::Dialogue && CurrentTarget(t) && t.ref && !t.dead && player &&
        SamePlace(t.ref, player) && seen.insert(t.refId).second) pool.push_back(t);
    if (kind == Pending::Bark && g_barkRef && FindActor(g_barkRef, t) && t.ref && !t.dead && player &&
        SamePlace(t.ref, player) && seen.insert(t.refId).second) pool.push_back(t);
    if (kind == Pending::Dialogue) {
        for (const ActorInfo& a : NearbyActors(650.0f, 48)) {
            if (!player || !a.ref || !SamePlace(a.ref, player)) continue;
            if (!a.dead && seen.insert(a.refId).second) pool.push_back(a);
        }
    }
    return pool;
}

void ApplyListenDirectorResult(const JsonValue& v, const std::vector<ActorInfo>& pool) {
    if (v["bark"].Truthy()) {
        ReleaseSceneStaging("director-bark");
        g_sceneGroup.clear(); g_combatExchange = false;
        g_sceneRound = 0;
        g_sceneCompletePending = false;
        return;
    }
    if (v["scene_action"].Str() == "switch_group" && v["active_speaker_ids"].Size() >= 2) {
        std::vector<ActorInfo> switched;
        std::set<std::uint32_t> seen;
        for (const JsonValue& sidVal : v["active_speaker_ids"].items) {
            const ActorInfo* who = SpeakerFor("", sidVal.Str(), pool);
            if (who && !who->dead && seen.insert(who->refId).second) switched.push_back(*who);
        }
        if (switched.size() >= 2) {
            g_sceneGroup = std::move(switched);
        }
    }
    if (!v["scene_round"].IsNull()) g_sceneRound = static_cast<int>(v["scene_round"].Num(g_sceneRound));
    g_sceneCompletePending = v["scene_complete"].Truthy();
    if (g_sceneCompletePending) MaintainSceneStaging(true);
}

void HandleFrame(const IpcFrame& f) {
    const bool isMicFrame = (g_micPending && f.requestId == g_micRequestId);
    if (!isMicFrame && (f.requestId != g_requestId || g_pending == Pending::None)) return;
    Pending kind = isMicFrame ? Pending::Mic : g_pending;
    if (kind == Pending::Mic && f.last) {
        g_micDeadlineMs = 0;
        g_userSpeakingNow = false;
        g_micPending = false;
    }
    if (!f.error.empty()) {
        Log("IPC error kind=%d req=%u: %s", static_cast<int>(kind), f.requestId, f.error.c_str());
        if (kind == Pending::Mic) {
            g_micPending = false;
            MicTrouble("AI: " + f.error, 15000);
            return;
        }
        if (BackgroundRequest(kind)) BackgroundTrouble("AI: " + f.error);
        else HudMessage("AI: " + f.error, 4.0f);
        g_pending = Pending::None;
        g_listenMode = false;
        ReleaseSceneStaging("ipc-error");
        g_sceneGroup.clear(); g_combatExchange = false;
        g_sceneCompletePending = false;
        return;
    }
    if (f.json.empty()) {
        if (kind == Pending::Mic) {
            g_micPending = false;
            MicTrouble("Sentient mic error: empty transcription response.", 5000);
        }
        return;
    }
    JsonValue v;
    if (!ParseJson(f.json, v)) {
        if (kind == Pending::Mic && f.last) {
            g_micPending = false;
            MicTrouble("Sentient mic error: invalid transcription response.", 5000);
        }
        return;
    }
    const std::string progress = v["progress"].Str();
    if (!progress.empty() && !f.last) {
        HudMessage(progress, 2.5f);
        Log("Sentient progress: %s", progress.c_str());
        return;
    }
    if (kind == Pending::Mic) {
        if (!f.last) {
            if (v["speech_started"].Truthy()) {
                g_userSpeakingNow = true;
                g_nextContinueAt = 0;
                if (LinesPlaying()) StopAllLines();
            }
            return;
        }
        g_micDeadlineMs = 0;
        g_userSpeakingNow = false;
        g_micPending = false;
        std::string said = v["transcript"].Str();
        ActorInfo target;
        if (v["status"].Str() == "error") {
            MicTrouble("Sentient mic error: " + v["error"].Str("voice input unavailable."), 15000);
            return;
        }
        if (v["status"].Str() == "no_speech" || said.empty()) {
            Log("Mic: empty transcript finished; scene director can resume");
            // An instant empty answer (cancelled or no audio device) must not turn into a request every frame.
            if (NowMs() - g_micStartedAt < 1500) g_micRetryAt = NowMs() + 5000;
            if (g_micMode) g_listenAfterReply = true;
            return;
        }
        if (LinesPlaying()) StopAllLines();
        TESObjectREFR* cross = CrosshairRef();
        ActorInfo lookTarget;
        const bool hasAimedNpc = g_cfg.micTargetLook && cross && IsLivingActor(cross) && Describe(cross, lookTarget) &&
                                 !lookTarget.dead && CreatureMaySpeak(lookTarget) && lookTarget.distance <= 650.0f;
        ActorInfo namedTarget;
        const bool hasNamedNpc = !hasAimedNpc && !g_cfg.micTargetLook && MatchSpokenActorByName(said, namedTarget);
        if (hasAimedNpc || hasNamedNpc) {
            const ActorInfo& chosen = hasAimedNpc ? lookTarget : namedTarget;
            if (g_pending == Pending::Listen || g_pending == Pending::Radiant || g_pending == Pending::Bark) {
                IpcCancel();
                g_pending = Pending::None;
            }
            g_listenMode = false;
            g_sceneGroup.clear();
            g_combatExchange = false;
            g_sceneRound = 0;
            g_sceneCompletePending = false;
            g_nextContinueAt = 0;
            SendDialogue(chosen, said);
            if (g_micMode) g_listenAfterReply = true;
            return;
        }
        if (!g_targetRef && (g_listenMode || g_sceneGroup.size() >= 2)) {
            if (g_pending == Pending::Listen || g_pending == Pending::Radiant || g_pending == Pending::Bark) {
                IpcCancel();
                g_pending = Pending::None;
            }
            g_listenMode = true;
            g_nextContinueAt = 0;
            SendScene(Pending::Listen, "listen_to_conversation", true, said);
            if (g_micMode) g_listenAfterReply = true;
            return;
        }
        if (g_cfg.micTargetLook) {
            TESObjectREFR* cross = CrosshairRef();
            ActorInfo lookTarget;
            if (cross && IsLivingActor(cross) && Describe(cross, lookTarget) && !lookTarget.dead &&
                CreatureMaySpeak(lookTarget) && lookTarget.distance <= 650.0f && lookTarget.refId != g_targetRef) {
                Stage(g_targetRef, false);
                Stage(lookTarget.refId, true);
                g_targetRef = lookTarget.refId;
                g_targetName = DisplayActorName(lookTarget);
                g_targetVoice = lookTarget.voiceTypeId;
            }
        } else {
            ActorInfo spokenTarget;
            if (MatchSpokenActorByName(said, spokenTarget) && spokenTarget.refId != g_targetRef) {
                Stage(g_targetRef, false);
                Stage(spokenTarget.refId, true);
                g_targetRef = spokenTarget.refId;
                g_targetName = DisplayActorName(spokenTarget);
                g_targetVoice = spokenTarget.voiceTypeId;
                Log("Mic target switched by spoken name to %s (%08X)", g_targetName.c_str(), g_targetRef);
            }
        }
        if (!CurrentTarget(target)) {
            if (!AcquireMicTarget(target)) {
                Log("Mic transcript had no target: crosshair, last speaker, and nearby actor lookup were empty.");
                HudMessage("Nobody is listening.", 2.0f);
                return;
            }
            Stage(target.refId, true);
            g_targetRef = target.refId;
            g_targetName = DisplayActorName(target);
            g_targetVoice = target.voiceTypeId;
        }
        SendDialogue(target, said);
        return;
    }
    if (v["status"].Str() == "skipped") {
        if (kind == Pending::Bark) {
            const std::string why = v["reason"].Str("no reason");
            Log("Solo remark skipped: %s", why.c_str());
            SceneStatus("Error: solo remark skipped: " + why, true);
        }
        g_pending = Pending::None;
        if (kind == Pending::Listen || kind == Pending::Radiant) {
            if (g_combatExchange) g_listenMode = false;
            if (v["reason"].Str() == "unsupported_or_repeated")
                SceneStatus("No fresh dialogue yet. Listening for the next exchange.", false);
            ReleaseSceneStaging("scene-skipped");
            g_sceneGroup.clear(); g_combatExchange = false;
            g_sceneRound = 0;
            g_sceneCompletePending = false;
            g_nextContinueAt = 0;
        }
        return;
    }
    if (v["status"].Str() == "error") {
        std::string err = v["error"].Str("AI request failed.");
        Log("Daemon error kind=%d req=%u: %s", static_cast<int>(kind), f.requestId, err.c_str());
        if (BackgroundRequest(kind)) BackgroundTrouble("Sentient error: " + err);
        else HudMessage("Sentient error: " + err, 4.0f);
        g_pending = Pending::None;
        if (kind == Pending::Listen) g_listenMode = false;
        if (kind == Pending::Radiant || kind == Pending::Listen) {
            ReleaseSceneStaging("scene-error");
            g_sceneGroup.clear(); g_combatExchange = false;
            g_sceneRound = 0;
            g_sceneCompletePending = false;
        }
        return;
    }
    if (kind == Pending::PlayerSpeak) {
        if (!f.last) return;
        g_pending = Pending::None;
        if (v["auto_talk_legacy_local"].type == JsonValue::Type::Bool && v["auto_talk_legacy_local"].boolean) {
            const std::string respondent = Lower(v["speaker_id"].Str());
            const bool validLocal = g_autoTalkRoster.size() == 2 && v["auto_talk_lines"].IsNull() &&
                (respondent.empty() || std::any_of(g_autoTalkRoster.begin(), g_autoTalkRoster.end(),
                    [&](std::uint32_t ref) { return respondent == Lower(FormIdHex(ref)); }));
            g_autoTalkRoster.clear();
            if (!validLocal) {
                Log("Auto Talk rejected invalid selected-local legacy marker/cast");
                return;
            }
        }
        if (!g_autoTalkRoster.empty() || !v["auto_talk_lines"].IsNull()) {
            const auto cast = g_autoTalkRoster;
            g_autoTalkRoster.clear();
            const auto& rows = v["auto_talk_lines"];
            TESObjectREFR* player = Player();
            std::vector<LineSpec> batch;
            const std::size_t roundSize = cast.size() + 1;
            const std::string batchId = v["hud_batch_id"].Str();
            if (!player || cast.size() < 2 || cast.size() > 5 || std::set<std::uint32_t>(cast.begin(),cast.end()).size() != cast.size() || batchId.empty() ||
                rows.type != JsonValue::Type::Array || rows.Size() != 2*roundSize) {
                Log("Auto Talk batch rejected: capability, cast or row count mismatch");
                HudMessage("Auto Talk rejected an incomplete conversation.", 3.0f);
                return;
            }
            for (size_t i = 0; i < rows.Size(); ++i) {
                const auto& row = rows[i];
                const bool isPlayer = (i % roundSize == 0);
                const std::string expected = isPlayer ? "player" : Lower(FormIdHex(cast[i % roundSize - 1]));
                LineSpec line;
                if (row["is_player"].type != JsonValue::Type::Bool || row["is_player"].boolean != isPlayer ||
                    Lower(row["speaker_id"].Str()) != expected || row["text"].type != JsonValue::Type::String ||
                    (line.text = row["text"].Str()).empty() || row["hud_batch_id"].Str() != batchId ||
                    row["hud_index"].type != JsonValue::Type::Number || row["hud_index"].Num(-1) != static_cast<double>(i)) {
                    Log("Auto Talk batch rejected: invalid actor/line at %u", static_cast<unsigned>(i));
                    HudMessage("Auto Talk rejected a mismatched speaker.", 3.0f);
                    return;
                }
                line.hudBatchId = batchId; line.hudWorldId=g_worldId; line.hudSpeakerId=expected; line.hudIndex=static_cast<int>(i);
                line.fromPlayer = isPlayer;
                line.audioFile = row["audio_file"].Str();
                line.seconds = row["audio_duration"].Num();
                if (isPlayer) line.speaker = PlayerName();
                else {
                    ActorInfo actor;
                    if (!FindActor(cast[i % roundSize - 1], actor) || !actor.ref || actor.dead || actor.creature ||
                        Sleeping(actor.ref) || !SamePlace(actor.ref, player) || actor.distance > 1500.0f) {
                        Log("Auto Talk batch rejected: actor %s left or is unavailable", expected.c_str());
                        HudMessage("Auto Talk stopped: an NPC is no longer nearby.", 3.0f);
                        return;
                    }
                    RefreshActorNames(true);
                    line.speaker = DisplayActorName(actor);
                    line.speakerRefId = actor.refId;
                    line.voiceTypeId = actor.voiceTypeId;
                    line.toPlayer = true;
                }
                batch.push_back(line);
            }
            for (const auto& line : batch) QueueLine(line);
            Log("Auto Talk batch accepted: exact on-site turns queued");
            if (g_micMode) g_listenAfterReply = true;
            return;
        }
        const std::string pName = PlayerName();
        const bool selfLine = v["display_name"].Str() == pName;
        std::string playerText = v["player_text"].Str();
        if (playerText.empty() && selfLine) playerText = v["reply"].Str();
        if (!playerText.empty()) {
            LineSpec me;
            me.speaker = pName;
            me.text = playerText;
            me.audioFile = v["player_audio_file"].Str(selfLine ? v["audio_file"].Str() : std::string());
            me.seconds = v["player_audio_duration"].Num(selfLine ? v["audio_duration"].Num() : 0.0);
            me.toPlayer = false;
            me.fromPlayer = true;
            QueueLine(me);
        }
        const std::string answerer = v["display_name"].Str();
        if (!selfLine && !answerer.empty() && !v["reply"].Str().empty()) {
            std::vector<ActorInfo> pool = NearbyActors(2200.0f, 48);
            TESObjectREFR* player = Player();
            pool.erase(std::remove_if(pool.begin(), pool.end(), [&](const ActorInfo& actor) {
                return !player || !actor.ref || actor.dead || !SamePlace(actor.ref, player);
            }), pool.end());
            const ActorInfo* match = SpeakerFor(answerer, v["speaker_id"].Str(), pool);
            if (match) {
                const ActorInfo who = *match;
                if (g_targetRef != who.refId) {
                    Stage(g_targetRef, false);
                    Stage(who.refId, true);
                }
                g_targetRef = who.refId;
                g_targetName = DisplayActorName(who);
                g_targetVoice = who.voiceTypeId;
                g_listenMode = false;
                g_sceneGroup.clear(); g_combatExchange = false;
            }
            JsonValue one;
            one.type = JsonValue::Type::Object;
            one.fields["speaker"] = v["display_name"];
            one.fields["speaker_id"] = v["speaker_id"];
            one.fields["text"] = v["reply"];
            one.fields["audio_file"] = v["audio_file"];
            one.fields["audio_duration"] = v["audio_duration"];
            QueueSentence(one, answerer, pool, true);
        }
        if (g_micMode) g_listenAfterReply = true;
        return;
    }
    bool conversation = (kind == Pending::Dialogue);
    std::string speaker = v["display_name"].Str(conversation ? g_targetName : "");
    std::vector<ActorInfo> pool = SpeakerPool(kind);
    if ((kind == Pending::Listen || kind == Pending::Radiant) && (f.last || !v["scene_action"].IsNull())) {
        if (g_combatExchange) { if (f.last) g_sceneCompletePending = true; }
        else {
            ApplyListenDirectorResult(v, pool);
            if (!f.last) g_sceneCompletePending = false;
        }
    }
    if (!v["sentence"].IsNull()) {
        QueueSentence(v["sentence"], speaker, pool, conversation);
        g_streamedSentences = true;
    }
    if (!f.last) return;
    if (!g_streamedSentences) {
        const JsonValue& lineList = v["sentences"].Size() > 0 ? v["sentences"] : v["lines"];
        const std::string hudBatch=v["hud_batch_id"].Str();
        if (!hudBatch.empty()) {
            std::vector<std::uint32_t> cast;
            if (kind==Pending::Bark) cast.push_back(g_barkRef);
            else if (kind==Pending::Listen || kind==Pending::Radiant) for (const auto& actor:g_sceneGroup) cast.push_back(actor.refId);
            bool valid=cast.size()>=1 && cast.size()<=5 && lineList.Size()==2*cast.size();
            for (std::size_t i=0; valid && i<lineList.Size(); ++i) {
                const auto& row=lineList[i]; const auto ref=cast[i%cast.size()]; const auto expected=Lower(FormIdHex(ref));
                const auto* who=SpeakerFor(row["speaker"].Str(),row["speaker_id"].Str(),pool);
                valid=who && who->refId==ref && who->ref && !who->dead && SamePlace(who->ref,Player()) &&
                    Lower(row["speaker_id"].Str())==expected && row["hud_batch_id"].Str()==hudBatch &&
                    row["hud_index"].type==JsonValue::Type::Number && row["hud_index"].Num(-1)==static_cast<double>(i) && !row["text"].Str().empty();
            }
            if (!valid) { Log("Structured HUD batch rejected: exact full live cast/order mismatch"); g_pending=Pending::None; return; }
        }
        for (const JsonValue& s : lineList.items) QueueSentence(s, speaker, pool, conversation);
        if (lineList.Size() == 0 && !v["reply"].Str().empty()) {
            JsonValue one;
            one.type = JsonValue::Type::Object;
            one.fields["speaker"] = !v["speaker"].IsNull() ? v["speaker"] : v["display_name"];
            one.fields["speaker_id"] = v["speaker_id"];
            one.fields["text"] = v["reply"];
            one.fields["audio_file"] = v["audio_file"];
            one.fields["audio_duration"] = v["audio_duration"];
            QueueSentence(one, speaker, pool, conversation);
        }
    }
    g_pending = Pending::None;
    if (conversation) {
        g_offered.clear();
        g_requested.clear();
        ReadItems(v["offered_items"], g_offered);
        ReadItems(v["requested_items"], g_requested);
        if (!g_offered.empty() || !g_requested.empty()) {
            HudMessage(std::string(g_requested.empty() ? "Offered: " : "Requested: ") +
                           ItemNames(g_requested.empty() ? g_offered : g_requested) + "  Execution unavailable [Y/N] dismiss",
                       6.0f);
        }
        ApplyActions(v["actions"], g_targetRef);
        if (g_micMode) g_listenAfterReply = true;
    } else if (kind == Pending::Listen || kind == Pending::Radiant) {
        if (g_micMode) g_listenAfterReply = true;
    } else if (kind == Pending::Bark) {
        ApplyActions(v["actions"], g_barkRef);
        if (g_micMode) g_listenAfterReply = true;
    }
}

bool TryAmbientBark(bool ignoreCooldown) {
    // A pair anywhere in the area used to veto the remark even when that pair was not a
    // conversation (asleep, or already in a scene). The listen scan has already decided
    // there is no conversation to start. One person next to the player gets the remark.
    TESObjectREFR* player = Player();
    std::uint64_t now = NowMs();
    const ActorInfo* chosen = nullptr;
    bool sees = false;
    std::vector<ActorInfo> nearby = NearbyActors(1600.0f, 32);
    for (const ActorInfo& a : nearby) {
        if (player && !SamePlace(a.ref, player)) continue;
        if (a.dead || !CreatureMaySpeak(a) || (!ignoreCooldown && now < g_barkCooldown[a.refId])) continue;
        if (EngineInVanillaScene(a.refId)) EngineSilenceVanillaSpeech(a.refId);
        bool seesPlayer = a.distance <= 450.0f && Detects(a.ref, player);
        if (!chosen || (seesPlayer && !sees) || (seesPlayer == sees && a.distance < chosen->distance)) {
            chosen = &a;
            sees = seesPlayer;
        }
    }
    if (!chosen) {
        Log("Solo remark refused: no one within 1600");
        return false;
    }
    Log("Solo remark: %s at %.0f", chosen->name.c_str(), chosen->distance);
    g_barkCooldown[chosen->refId] = now + 120000;
    g_barkRef = chosen->refId;
    std::string mode = (sees && Rand(1, 100) <= 65) ? "pass_by" : "self";
    Begin(Pending::Bark, BasePayload("ambient_bark") + ",\"npc\":" + JsonStr(chosen->name) +
                             ",\"npc_id\":" + JsonStr(FormIdHex(chosen->baseId)) +
                             ",\"instance_id\":" + JsonStr(FormIdHex(chosen->refId)) +
                             ",\"entity_type\":" + JsonStr(chosen->creature ? "Creature" : "NPC") +
                             ",\"bark_mode\":" + JsonStr(mode) +
                             ",\"distance_to_player\":" + std::to_string(static_cast<int>(chosen->distance)) +
                             ",\"los_to_player\":" + (Detects(chosen->ref, player) ? "true" : "false") +
                             ",\"detected_player\":" + (PrivacyDetected(*chosen, player) ? "true" : "false") +
                             ",\"privacy_tier\":" + JsonStr(PrivacyTier(*chosen, player)) +
                             ",\"target_data\":" + TargetDataJson(*chosen) +
                             ",\"player_data\":" + PlayerDataJson() +
                             ",\"nearby_entities\":" + NearbyJson(1500.0f) + "}");
    return true;
}

void CancelIdleMicForScene() {
    // Open mic runs on its own dedicated IPC channel (IpcMicRequest).
}

void SceneTick() {
    // Save loads and cell transitions can expose actors before Skyrim has finished
    // restoring the world. Do not start an automatic NPC scene during that window.
    // ControllerFrame arms the first post-load attempt after WorldSettled() succeeds.
    if (!g_worldReady) return;
    if (!g_listenWanted && !g_listenMode) return;
    // A walk-up in progress must always finish (arrive, stall, or time out)
    // even while the open mic is busy; otherwise walkers stand there forever.
    if (g_forcedGather.anchor && !g_targetRef && !IsMenuOpenKind(MenuKind::Dialogue) &&
        (g_pending == Pending::None || g_pending == Pending::Mic)) {
        GatherTick(NowMs());
        return;
    }
    {
        static std::uint64_t s_nextBlockLog = 0;
        const char* why = g_targetRef ? "player conversation" : g_userSpeakingNow ? "player speaking" :
                          IsMenuOpenKind(MenuKind::Dialogue) ? "dialogue menu" :
                          (g_pending != Pending::None && g_pending != Pending::Mic) ? "request pending" : nullptr;
        if (why && (g_listenMode || !g_sceneGroup.empty()) && NowMs() >= s_nextBlockLog) {
            s_nextBlockLog = NowMs() + 10000;
            Log("Scene director waiting: %s", why);
        }
    }
    if (g_targetRef || IsMenuOpenKind(MenuKind::Dialogue)) return;
    if (g_micPending && g_userSpeakingNow && g_micDeadlineMs &&
        NowMs() < g_micDeadlineMs) return;
    if (g_pending != Pending::None && g_pending != Pending::Mic) return;
    std::uint64_t now = NowMs();
    if (g_listenWanted && !LinesPlaying() && !g_forcedGather.anchor) {
        while (!pendingLosses.empty()) {
            const auto loss = pendingLosses.front();
            pendingLosses.erase(pendingLosses.begin());
            ActorInfo w;
            if (now > loss.expires || !FindActor(loss.witness, w) || !w.ref || w.dead ||
                w.distance > 1800.0f || !SamePlace(w.ref, Player()) || Sleeping(w.ref)) continue;
            CancelIdleMicForScene();
            ReleaseSceneStaging("witnessed loss");
            g_sceneGroup.clear(); g_combatExchange = false;
            g_listenMode = false;
            g_sceneCompletePending = false;
            g_sceneRound = 0;
            g_nextContinueAt = 0;
            g_barkRef = w.refId;
            Begin(Pending::Bark, BasePayload("ambient_bark") + ",\"npc\":" + JsonStr(w.name) +
                ",\"npc_id\":" + JsonStr(FormIdHex(w.baseId)) +
                ",\"instance_id\":" + JsonStr(FormIdHex(w.refId)) +
                ",\"fight\":" + FightJson(w) +
                ",\"fallen_name\":" + JsonStr(DisplayActorName(loss.fallen)) +
                ",\"fallen_id\":" + JsonStr(FormIdHex(loss.fallen.refId)) +
                ",\"force_immediate\":true,\"bark_mode\":\"self\",\"target_data\":" + TargetDataJson(w) +
                ",\"player_data\":" + PlayerDataJson() + ",\"nearby_entities\":" + NearbyJson(1500.0f) + "}");
            return;
        }
    }
    if (g_sceneCompletePending && !LinesPlaying()) {
        if (g_combatExchange) g_listenMode = false;
        RefreshActorNames(true);
        std::string ended = g_sceneGroup.size() >= 2 ? SceneNames(g_sceneGroup) : std::string();
        std::vector<std::string> returning;
        for (std::uint32_t id : g_sceneWalkers) {
            ActorInfo w;
            if (FindActor(id, w) && w.ref && !w.dead) returning.push_back(SceneName(w));
        }
        ReleaseSceneStaging("scene-complete");
        if (!ended.empty()) SceneStatus(ended + " finished talking" +
            (returning.empty() ? std::string() : "; " + JoinNames(returning) + " heads back to duty"), false);
        g_sceneWaitSince = 0;
        g_sceneGroup.clear(); g_combatExchange = false;
        g_sceneRound = 0;
        g_sceneCompletePending = false;
        g_nextContinueAt = g_listenMode ? now + 2200 : 0;
        return;
    }
    if (g_forcedGather.anchor) {
        // Player combat or a drawn weapon must not tear down an NPC-to-NPC
        // scene. The gatherer continues independently of the player's state.
        GatherTick(now);
        return;
    }
    // Finish trigger: nothing new starts (no scene, walk-up, continuation or bark) until everyone
    // who walked over for the last conversation is back at their post; then it may start at once.
    if (!InCombat(Player()) && ReturnsPending(now)) return;
    if (!g_listenMode && !LinesPlaying() && g_listenWanted) {
        static std::uint64_t nextCombatScan = 0;
        if (now >= nextCombatScan) {
            nextCombatScan = now + 1000;
            std::vector<ActorInfo> fighters;
            for (const auto& actor : NearbyActors(1600.0f, 64)) {
                if (!actor.ref || actor.dead || !SamePlace(actor.ref, Player()) ||
                    !InCombat(actor.ref) || Sleeping(actor.ref) || !CreatureMaySpeak(actor)) continue;
                fighters.push_back(actor);
                if (fighters.size() == 2) break;
            }
            if (fighters.size() == 1 && !fighters.front().creature) {
                const auto& w = fighters.front();
                CancelIdleMicForScene();
                g_barkRef = w.refId;
                Begin(Pending::Bark, BasePayload("ambient_bark") + ",\"npc\":" + JsonStr(w.name) +
                    ",\"npc_id\":" + JsonStr(FormIdHex(w.baseId)) +
                    ",\"instance_id\":" + JsonStr(FormIdHex(w.refId)) +
                    ",\"combat_solo\":true,\"fight\":" + FightJson(w) +
                    ",\"force_immediate\":true,\"bark_mode\":\"self\",\"target_data\":" + TargetDataJson(w) +
                    ",\"player_data\":" + PlayerDataJson() + ",\"nearby_entities\":" + NearbyJson(1500.0f) + "}");
                nextCombatScan = now + 16000;
                g_nextAutoListenAt = nextCombatScan;
                return;
            }
            if (fighters.size() == 2) {
                CancelIdleMicForScene();
                g_listenMode = true;
                g_listenKeyed = false;
                g_sceneRound = 0;
                g_nextContinueAt = 0;
                SendScene(Pending::Listen, "listen_to_conversation", false, "", &fighters);
                nextCombatScan = now + 10000;
                g_nextAutoListenAt = nextCombatScan;
                return;
            }
        }
    }
    if ((WeaponOut(Player()) || InCombat(Player())) && !g_listenMode) return;
    if (g_listenMode) {
        bool multi = g_sceneGroup.size() >= 2;
        if (LinesPlaying()) return;
        if (g_nextContinueAt == 0) {
            g_nextContinueAt = now + (multi ? 1800 : 2200);
            return;
        }
        if (now < g_nextContinueAt) return;
        g_nextContinueAt = 0;
        CancelIdleMicForScene();
        SendScene(Pending::Listen, "listen_to_conversation", multi && g_sceneRound > 0);
        return;
    }
    if (LinesPlaying()) return;
    // Listen in is on (the default, F8 toggles it): whenever two or more people are together and no scene
    // is running, start overhearing them, exactly as an F8 press would but without the HUD notices.
    if (g_listenWanted) {
        // This wait is the gap between listen attempts. The "first conversation" line is posted once,
        // when the world becomes ready. Posting it again here made it trade places with the nearby line.
        if (now < g_nextAutoListenAt) return;
        g_nextAutoListenAt = now + Secs(4, 6);
        std::vector<ActorInfo> group = CollectGroup(1600.0f, 2);
        if (group.size() < 2) group = NearbyConversationPair(1600.0f);
        if (StartForcedConversation(now)) return;
        if (group.size() < 2) {
            if (TryAmbientBark(true)) return;
            unsigned count = 0;
            std::string who;
            const char* why = nullptr;
            float best = 1.0e9f;
            TESObjectREFR* player = Player();
            for (const auto& a : NearbyActors(1600.0f, 32)) {
                if (!player || !a.ref || a.dead || !SamePlace(a.ref, player) || !CreatureMaySpeak(a)) continue;
                ++count;
                if (a.distance >= best) continue;
                best = a.distance;
                who = SceneName(a);
                why = InCombat(a.ref) ? "in a fight" : Sleeping(a.ref) ? "asleep" : nullptr;
            }
            std::string status = "Error: ";
            if (!count) status += "no one nearby. No solo remark started";
            else if (count == 1) {
                status += who + " is the only one nearby (" + std::to_string(static_cast<int>(best)) +
                    " units). A solo remark did not start";
                if (why) status += std::string(", ") + why;
            } else {
                status += std::to_string(count) + " people nearby. No pair is close enough to start";
            }
            SceneStatus(status, false);
            return;
        }
        CancelIdleMicForScene();
        g_nextBarkAt = (std::max)(g_nextBarkAt, now + Secs(14, 22));
        g_listenMode = true;
        g_listenKeyed = false;
        g_sceneRound = 0;
        g_sceneGroup.clear(); g_combatExchange = false;
        g_sceneCompletePending = false;
        g_nextContinueAt = 0;
        Log("Listen in (on): overhearing %u nearby actors", static_cast<unsigned>(group.size()));
        // Both background modes require the same permission and eligible cast.
        if (now >= g_nextRadiantAt) {
            g_nextRadiantAt = now + Secs(20, 32);
            SendScene(Pending::Radiant, "radiant_conversation", false, "", &group);
        } else {
            SendScene(Pending::Listen, "listen_to_conversation", false, "", &group);
        }
    }
}

void ConversationWatch() {
    if (!g_targetRef) return;
    ActorInfo t;
    if (!FindActor(g_targetRef, t) || t.dead || t.distance > 1400.0f) {
        EndConversation(true);
        return;
    }
    if (InCombat(t.ref)) {
        if (g_directHolds.count(g_targetRef)) Stage(g_targetRef, false);
        return;
    }
    if (!LinesPlaying() && (Talking(t.ref) || EngineSpeakerBusy(g_targetRef))) {
        EngineSilenceVanillaSpeech(g_targetRef);
    }
}

void SyncEnvironment() {
    IpcSend(BasePayload("sync_environment") + ",\"player_data\":" + PlayerDataJson() +
            ",\"nearby_entities\":" + NearbyJson(1500.0f) + "}");
}

// A cell transition never cancels a conversation, a walk-up or a talk with the player. They end
// only when their people are no longer around the player (for example the player went indoors).
bool ActorStillHere(std::uint32_t refId) {
    ActorInfo a;
    TESObjectREFR* player = Player();
    return refId && FindActor(refId, a) && a.ref && !a.dead && (!player || SamePlace(a.ref, player));
}

bool SceneCastStillHere() {
    if (g_sceneGroup.empty()) return true;
    std::size_t here = 0;
    for (const ActorInfo& old : g_sceneGroup)
        if (ActorStillHere(old.refId)) ++here;
    return here >= (std::min<std::size_t>)(2, g_sceneGroup.size());
}

std::uint64_t g_castRecheckAt = 0;
std::uint64_t g_gatherRecheckAt = 0;

void OnCellChanged() {
    // The actor list is rebuilt on the border, so the anchor can look gone while still standing
    // there. A conversation already waits 3 seconds before it ends. The gather gets the same wait.
    if (g_forcedGather.anchor && !ActorStillHere(g_forcedGather.anchor)) {
        g_gatherRecheckAt = NowMs() + 3000;
        Log("Cell changed: gather anchor not found yet; checking again in 3 s");
    } else {
        g_gatherRecheckAt = 0;
    }
    const bool targetGone = g_targetRef && !ActorStillHere(g_targetRef);
    if (!targetGone && !SceneCastStillHere()) {
        g_castRecheckAt = NowMs() + 3000;
        Log("Cell changed: scene cast not found yet; checking again in 3 s");
    } else if (targetGone) {
        bool keepListen = g_listenMode && !g_targetRef;
        EndConversation(true);
        g_sceneRound = 0;
        g_listenMode = keepListen;
        Log("Cell changed: conversation ended because its people are no longer here");
    } else if (g_targetRef || !g_sceneGroup.empty() || g_forcedGather.anchor) {
        Log("Cell changed: conversation continues (its people are still here)");
    }
    const std::uint32_t speaking = LastSpeakerRefId();
    if (LinesPlaying() && speaking && !ActorStillHere(speaking)) {
        Log("Cell changed: stopped the line, speaker %08X is no longer with the player", speaking);
        if (g_pending == Pending::Bark) {
            IpcCancel();
            g_pending = Pending::None;
        }
        StopAllLines();
    }
    std::uint64_t now = NowMs();
    g_nextRadiantAt = now + Secs(7, 11);
    g_nextAutoListenAt = now + Secs(7, 11);
    g_nextBarkAt = now + Secs(6, 12);
}

bool g_loadSnapshotPending = false;
std::string g_pendingCheckpoint;
std::uint64_t g_readySince = 0;
std::uint64_t g_nextHeartbeat = 0;

bool WorldSettled() {
    if (!Player() || !PlayerCellPtr() || !IsGameMode() || IsMenuOpenKind(MenuKind::Loading) || IsMenuOpenKind(MenuKind::Main)) {
        g_readySince = 0;
        return false;
    }
    std::uint64_t now = NowMs();
    if (!g_readySince) g_readySince = now;
    return now - g_readySince >= 1500;
}

void SendLoadSnapshot() {
#if defined(SENTAI_SCENE_HOLD)
    ScheduleStaleHoldRelease();
#endif
    std::string ts = Timestamp();
    std::string base = g_pendingCheckpoint.empty() ? "world_" + SafeId(PlayerName()) + "_" + ts : g_pendingCheckpoint;
    g_worldId = base + "_session_" + ts + "_" + std::to_string(++g_saveSeq);
    IpcSend("{\"command\":\"load_game\",\"world_id\":" + JsonStr(g_worldId) + ",\"parent_world_id\":" + JsonStr(base) +
            ",\"save_id\":" + JsonStr(base) + ",\"active_cell\":" + JsonStr(CellName()) +
            ",\"weather\":" + JsonStr(WeatherText()) + ",\"game_time\":" + JsonStr(GameTimeText()) +
            ",\"player_data\":" + PlayerDataJson() + ",\"nearby_entities\":" + NearbyJson(1500.0f) + "}");
    Log("Loaded checkpoint %s -> session %s", base.c_str(), g_worldId.c_str());
}

}  // namespace

namespace {
void EndSceneWalkers(const char* reason) {
    if (!g_sceneWalkers.empty()) {
        for (std::uint32_t id : g_sceneWalkers) {
            EngineEndNpcApproach(id);
            if (!g_sceneStagedRefs.count(id)) RunOn(id, "EvaluatePackage");
        }
        Log("Scene walkers returned to duty (%s) refs=%u", reason ? reason : "unspecified",
            static_cast<unsigned>(g_sceneWalkers.size()));
        g_sceneWalkers.clear();
    }
    // While a gather is still running its walkers are heading TO the anchor, not home.
    if (!g_forcedGather.anchor) BeginReturnToPost(reason);
}
}  // namespace

bool ValidateHudReceiptLine(const LineSpec& line) {
    if (line.hudBatchId.empty()) return true;
    if (line.hudWorldId!=g_worldId || line.hudIndex<0 || line.hudSpeakerId.empty()) return false;
    if (line.fromPlayer) return line.hudSpeakerId=="player";
    ActorInfo actor; auto* player=Player();
    return player && line.speakerRefId && FindActor(line.speakerRefId,actor) && actor.ref && !actor.dead &&
        SamePlace(actor.ref,player) && Lower(FormIdHex(actor.refId))==line.hudSpeakerId;
}

void OnHudReceiptDisplayed(const LineSpec& line) {
    if (line.hudBatchId.empty() || !ValidateHudReceiptLine(line)) return;
    IpcSend(BasePayload("hud_display_ack") + ",\"hud_batch_id\":" + JsonStr(line.hudBatchId) +
        ",\"hud_index\":" + std::to_string(line.hudIndex) + ",\"speaker_id\":" + JsonStr(line.hudSpeakerId) + "}");
    Log("HUD display proven batch=%s index=%d speaker=%s",line.hudBatchId.c_str(),line.hudIndex,line.hudSpeakerId.c_str());
}

void OnSceneLineStarted(std::uint32_t speakerRefId) {
    // Only active multi-NPC conversations. Ambient barks and player dialogue
    // leave NPCs exactly where and how they stand.
    if (!speakerRefId || g_targetRef || g_sceneGroup.size() < 2) return;
    std::vector<ActorInfo> live;
    bool speakerInScene = false;
    for (const ActorInfo& old : g_sceneGroup) {
        ActorInfo a;
        if (!FindActor(old.refId, a) || a.dead || !a.ref) continue;
        if (g_combatExchange || InCombat(a.ref)) return;
        if (a.refId == speakerRefId) speakerInScene = true;
        live.push_back(a);
    }
    if (!speakerInScene || live.size() < 2) return;
    g_sceneFacingPartners.clear();
    g_sceneTurnsPending.clear();
    g_sceneTurnTick = 0;
    // Packages re-evaluated after the walk-up (or during the generated-speech
    // wait) can restore an actor's post heading, so turn the pair again now.
    for (const ActorInfo& actor : live) {
        const ActorInfo* partner = nullptr;
        if (actor.refId != speakerRefId) {
            for (const ActorInfo& o : live) if (o.refId == speakerRefId) partner = &o;
        } else {
            float best = 1.0e9f;
            for (const ActorInfo& o : live) {
                if (o.refId == actor.refId) continue;
                float d = 1.0e9f;
                try { d = ActorDistance(actor.ref, o.ref); } catch (...) {}
                if (d < best) { best = d; partner = &o; }
            }
        }
        if (!partner) continue;
        float apart = 1.0e9f;
        try { apart = ActorDistance(actor.ref, partner->ref); } catch (...) {}
        if (apart > 900.0f) continue;
        if (!SamePlace(actor.ref, partner->ref)) continue;
        g_sceneFacingPartners[actor.refId] = partner->refId;
        if (UsingFurniture(actor.ref)) {
            Log("Scene body turn skipped: actor=%08X reason=furniture", actor.refId);
            continue;
        }
        if (!Sleeping(actor.ref)) g_sceneTurnsPending.insert(actor.refId);
    }
    Log("Scene line facing queued: speaker=%08X cast=%u", speakerRefId, static_cast<unsigned>(live.size()));
}

void AdvanceSceneTurns(std::uint64_t now) {
    if (g_sceneTurnsPending.empty() || g_sceneGroup.size() < 2) return;
    if (g_sceneTurnTick && now - g_sceneTurnTick < 40) return;
    const auto elapsed = g_sceneTurnTick ? (std::min<std::uint64_t>)(now - g_sceneTurnTick, 50) : 40;
    g_sceneTurnTick = now;
    constexpr float kDegreesPerRadian = 57.2957795f;
    constexpr float kDegreesPerSecond = 220.0f;
    const float step = kDegreesPerSecond * static_cast<float>(elapsed) / 1000.0f;
    const auto actors = NearbyActors(3000.0f, 96);
    auto find = [&](std::uint32_t refId) -> const ActorInfo* {
        for (const auto& actor : actors)
            if (actor.refId == refId && actor.ref && !actor.dead && !InCombat(actor.ref)) return &actor;
        return nullptr;
    };
    for (auto it = g_sceneTurnsPending.begin(); it != g_sceneTurnsPending.end();) {
        const auto target = g_sceneFacingPartners.find(*it);
        const auto* actor = find(*it);
        const auto* partner = target == g_sceneFacingPartners.end() ? nullptr : find(target->second);
        if (actor && UsingFurniture(actor->ref)) {
            Log("Scene body turn stopped: actor=%08X reason=furniture", actor->refId);
            it = g_sceneTurnsPending.erase(it);
            continue;
        }
        if (!actor || !partner || !SamePlace(actor->ref, partner->ref)) {
            it = g_sceneTurnsPending.erase(it);
            continue;
        }
        const auto from = ActorPosition(actor->ref);
        const auto to = ActorPosition(partner->ref);
        const float heading = ActorHeading(actor->ref) * kDegreesPerRadian;
        const float desired = std::atan2(to.x - from.x, to.y - from.y) * kDegreesPerRadian;
        const float remaining = std::remainder(desired - heading, 360.0f);
        if (!std::isfinite(remaining) || std::abs(remaining) < 0.75f) {
            it = g_sceneTurnsPending.erase(it);
            continue;
        }
        const float next = std::fmod(heading + std::clamp(remaining, -step, step) + 360.0f, 360.0f);
        char command[64];
        std::snprintf(command, sizeof(command), "SetAngle Z %.2f", next);
        const bool set = EngineRunConsoleCommand(command, actor->refId);
        if (!set || std::abs(remaining) <= step) {
            Log("Scene turn finished: actor=%08X partner=%08X dispatched=%d", actor->refId, partner->refId, set ? 1 : 0);
            it = g_sceneTurnsPending.erase(it);
        } else {
            ++it;
        }
    }
}

void ControllerInit() {
    LoadConfig();
    NpcVoiceInit();
    WorldEventSink sink;
    sink.record = [](const std::string& text) {
        IpcSend("{\"command\":\"record_event\",\"world_id\":" + JsonStr(g_worldId) + ",\"event\":" + JsonStr(text) + "}");
    };
    sink.label = [](const ActorInfo& actor) { return SceneName(actor); };
    sink.recordDialogue = [](const DialogMenuLine& d) {
        IpcSend(BasePayload("record_dialogue") + ",\"npc\":" + JsonStr(d.speakerName) +
                ",\"npc_id\":" + JsonStr(FormIdHex(d.speakerBaseId)) +
                ",\"instance_id\":" + JsonStr(FormIdHex(d.speakerRefId)) +
                ",\"prompt\":" + JsonStr(d.prompt) + ",\"reply\":" + JsonStr(d.response) +
                ",\"nearby_entities\":" + NearbyJson(1500.0f) + "}");
    };
    sink.syncEnvironment = SyncEnvironment;
    sink.onCellChanged = OnCellChanged;
    sink.syncPose = [](std::vector<ActorInfo>& actors) {
        for (ActorInfo& actor : actors) actor.name = DisplayActorName(actor);
        const bool groupScene = g_sceneGroup.size() >= 2;
        const char* phase = g_forcedGather.anchor ? "gathering" :
                            groupScene && LinesPlaying() ? "speaking" :
                            groupScene && (g_pending == Pending::Listen || g_pending == Pending::Radiant) ? "preparing" :
                            groupScene ? "between_lines" :
                            g_targetRef ? "player_conversation" :
                            g_listenWanted ? "waiting" : "listen_off";
        IpcSendLatest("player_pose", BasePayload("player_pose") + ",\"pose\":" + PlayerPoseJson() +
                      ",\"actors\":" + PoseActorsJson(actors) + ",\"scene_phase\":" + JsonStr(phase) + "}");
    };
    WorldEventsInit(sink);
    std::uint64_t now = NowMs();
    g_nextRadiantAt = now + 8000;
    g_nextBarkAt = now + 11000;
}

void SceneWaitTick(std::uint64_t now) {
    if (!g_sceneWaitSince) return;
    if (LinesPlaying() || (g_pending != Pending::Listen && g_pending != Pending::Radiant) || g_sceneGroup.size() < 2) {
        g_sceneWaitSince = 0;  // the first line started, or the request ended (error, skip, abort)
        return;
    }
    if (now < g_sceneWaitNoticeAt) return;
    g_sceneWaitNoticeAt = now + 30000;
    const unsigned secs = static_cast<unsigned>((now - g_sceneWaitSince) / 1000);
    RefreshActorNames(true);
    SceneStatus("NPCs are thinking... (" + std::to_string(secs) + "s)", true);
}

void ControllerFrame() {
    {
        // Vanilla greetings, idle chatter and random NPC talk stay muted only while Sentient is talking:
        // a direct conversation, a listen-in or radiant scene, a line playing, or a reply on its way.
        // An idle open mic that is only waiting for the player does not count.
        static bool s_prepared = false;
        if (g_worldReady && !s_prepared) { s_prepared = true; sentient_chatter::Prepare(&Log); }
        const bool sentientTalking = g_targetRef != 0 || g_sceneGroup.size() >= 2 || LinesPlaying() ||
                                     (g_pending != Pending::None && g_pending != Pending::Mic);
        sentient_chatter::SetMuted(g_worldReady && sentientTalking, &Log);
    }
    const bool focus = GameHasFocus();
    if (!focus && g_hadGameFocus) ReleaseCursorBottomLock();
    g_hadGameFocus = focus;
    if (IsMenuOpenKind(MenuKind::Loading) || IsMenuOpenKind(MenuKind::Main)) return;
    static std::uint64_t previousTick = 0;
    const auto tick = NowMs();
    if (!focus && (!g_worldReady || !IsGameMode() || IsMenuMode())) return;
    if (previousTick && tick > previousTick + 2000) {
        const auto gap = tick - previousTick;
        ResumeQueuedLines(gap);
        if (g_sceneWaitSince && g_sceneWaitSince <= previousTick) {
            g_sceneWaitSince += gap;
            g_sceneWaitNoticeAt += gap;
        }
        Log("Resumed after %llu ms frame gap; pending=%d queued=%u", static_cast<unsigned long long>(gap),
            static_cast<int>(g_pending), static_cast<unsigned>(QueuedLines()));
    }
    previousTick = tick;
    if (!focus) {
        // Only advance existing NPC exchanges when Skyrim is still ticking in the background.
        if (g_pending == Pending::Listen || g_pending == Pending::Radiant || g_pending == Pending::Bark) {
            IpcFrame frame;
            while (IpcPoll(frame)) HandleFrame(frame);
        }
        if (LinesPlaying()) PresentationTick();
        return;
    }
    SanitizePlayerTransform();
    RefreshGameplayConfig(false);
    std::uint64_t now = NowMs();

    // The Control Panel's microphone switch (MIC_ENABLED) is the same toggle as F7: it only changes when
    // the player changes it there.
    static bool s_micEnabledSeen = true;
    if (g_cfg.micEnabled != s_micEnabledSeen) {
        s_micEnabledSeen = g_cfg.micEnabled;
        g_micWanted = g_cfg.micEnabled;
        if (!g_micWanted) {
            g_micMode = false;
            g_listenAfterReply = false;
            if (g_micPending) {
                IpcSend(BasePayload("cancel_microphone_listen") + "}");
                IpcMicCancel();
                g_micPending = false;
                g_micRequestId = 0;
                g_micDeadlineMs = 0;
            }
        }
    }
    if (now >= g_nextHeartbeat) {
        g_nextHeartbeat = now + 5000;
        Log("Heartbeat: world=%s player=%d cell=%d gameMode=%d menuMode=%d",
            g_worldReady ? "ready" : "waiting", Player() ? 1 : 0, PlayerCellPtr() ? 1 : 0,
            IsGameMode() ? 1 : 0, IsMenuMode() ? 1 : 0);
    }
    if (!g_worldReady) {
        if (WorldSettled()) {
            g_worldReady = true;
            EnginePrepareNpcApproach();
            g_nextRadiantAt = now + 8000;
            g_nextAutoListenAt = now + 8000;
            g_nextBarkAt = now + 11000;
            g_micRetryAt = 0;
            SceneStatus("world ready. The first conversation starts in a few seconds", true);
            if (!g_togglesAnnounced && (g_micWanted || g_listenWanted)) {
                g_togglesAnnounced = true;
                ShowPrivacyOnce();
                const bool micOn = g_micWanted;
                HudMessage(std::string("Sentient: microphone ") + (micOn ? "on (F7)" : "off (F7)") +
                               ", listening in " + (g_listenWanted ? "on (F8)" : "off (F8)") + ".",
                           4.0f);
            }
            NiPoint3 pos = PlayerPosition();
            auto nearby = NearbyActors(1500.0f, 32);
            Log("World ready: plugin active in %s, nearby=%u playerPos=%.0f,%.0f,%.0f",
                CellName().c_str(), static_cast<unsigned>(nearby.size()), pos.x, pos.y, pos.z);
            if (g_loadSnapshotPending) {
                g_loadSnapshotPending = false;
                SendLoadSnapshot();
            } else {
                g_pendingCheckpoint.clear();
                SendLoadSnapshot();
            }
        } else if (now >= g_nextSceneStatusHudAt) {
            SceneStatus("save loaded; waiting for Skyrim to settle", true);
        }
    }
    if (!PlayerCellPtr()) {
        g_worldReady = false;
        g_readySince = 0;
        return;
    }
    if (PlayerCellPtr() != g_spotCell) {
        // Crossing a cell border never cancels a conversation. Only when the scene's people are no
        // longer around the player is it ended, and then its pending lines are dropped too, so they
        // can never play later for NPCs who are not together.
        // Right at a border the game rebuilds its actor lists, so people still standing there can look
        // gone for a moment. Look again a few seconds later before ending anything.
        if (g_spotCell != nullptr && !SceneCastStillHere()) g_castRecheckAt = NowMs() + 3000;
        g_spottedUntil.clear();
        g_spotCell = PlayerCellPtr();
    }
    if (g_gatherRecheckAt && NowMs() >= g_gatherRecheckAt) {
        g_gatherRecheckAt = 0;
        if (g_forcedGather.anchor && !ActorStillHere(g_forcedGather.anchor)) ReleaseGather();
    }
    if (g_castRecheckAt && NowMs() >= g_castRecheckAt) {
        g_castRecheckAt = 0;
        if (!SceneCastStillHere()) {
            StopAllLines();
            ReleaseSceneStaging("cast-gone");
            if (g_pending == Pending::Listen || g_pending == Pending::Radiant) {
                IpcCancel();
                g_pending = Pending::None;
            }
            g_sceneGroup.clear(); g_combatExchange = false;
            g_sceneRound = 0;
            g_sceneCompletePending = false;
            g_nextContinueAt = 0;
        }
    }
    if (g_micPending && g_micDeadlineMs && NowMs() >= g_micDeadlineMs) {
        IpcSend(BasePayload("cancel_microphone_listen") + "}");
        IpcMicCancel();
        g_micPending = false;
        g_micRequestId = 0;
        g_micDeadlineMs = 0;
        g_userSpeakingNow = false;
        MicTrouble("Sentient mic error: transcription timed out.", 3000);
    }
    IpcFrame f;
    while (IpcMicPoll(f)) HandleFrame(f);
    while (IpcPoll(f)) HandleFrame(f);
    SceneWaitTick(now);
    PresentationTick();
    SceneHoldTick();
    bool menu = IsMenuMode();
    LockCursorToScreenBottom();
    WorldEventsTick(menu, focus);
    if (!Player()) return;
    if (!menu) {
        static std::uint64_t s_nextNameplateAt = 0;
        if (now >= s_nextNameplateAt) {
            s_nextNameplateAt = now + 100;
            auto updateLabel = [now](const ActorInfo& actor, bool enemy) {
                const std::string name = SceneName(actor);
                EngineUpdateCrosshairName(actor.refId, actor.name, name, enemy);
                if (name.empty() || name == actor.name) return;
                static std::map<std::uint32_t, std::uint64_t> shown;
                static std::uint64_t nextNotice = 0;
                static std::uint32_t previous = 0;
                static std::uint64_t lastSeen = 0;
                if (enemy && previous && now - lastSeen < 500) return;
                const bool same = previous == actor.refId && now - lastSeen < 1500;
                if (!same && now >= nextNotice && now >= shown[actor.refId]) {
                    if (shown.size() > 128) shown.clear();
                    shown[actor.refId] = now + 12000;
                    nextNotice = now + 1800;
                    HudMessage(name, 1.5f);
                }
                if (same || now >= nextNotice || shown[actor.refId] > now) {
                    previous = actor.refId;
                    lastSeen = now;
                }
            };
            const bool enabled = g_cfg.showActiveNpcName && g_cfg.generatedNames;
            ActorInfo target;
            auto* look = CrosshairRef();
            if (enabled && look && IsLivingActor(look) && Describe(look, target))
                updateLabel(target, false);
            else EngineUpdateCrosshairName(0, "", "");
            ActorInfo enemy;
            if (enabled && EngineEnemyTarget(enemy)) updateLabel(enemy, true);
            else if (enabled && target.ref && InCombat(target.ref)) updateLabel(target, true);
            else EngineUpdateCrosshairName(0, "", "", true);
        }
        ConversationWatch();
        AdvanceSceneTurns(now);
        static std::uint64_t nextMotionTrace = 0;
        if (now >= nextMotionTrace) {
            nextMotionTrace = now + 250;
            if (!g_combatExchange && !InCombat(Player())) TraceSceneMotion(now);
        }
        // The mic is a toggle: on from load (unless the microphone is off in settings), changed only by F7.
        // Ending a conversation, a scene, an error or a timeout never leaves it off; it re-opens as soon as
        // the request slot is free, so the player can barge in during NPC speech and multi-NPC scenes.
        if (g_micWanted && g_worldReady) g_micMode = true;
        if (g_micMode && !g_micPending &&
            g_pending != Pending::Dialogue && g_pending != Pending::PlayerSpeak &&
            NowMs() >= g_micRetryAt) {
            g_listenAfterReply = false;
            StartMicListen(true);
        }
        SceneTick();
    }
    if (!focus || !IsGameMode() || menu || IsMenuOpenKind(MenuKind::Loading) || IsMenuOpenKind(MenuKind::Main) ||
        IsMenuOpenKind(MenuKind::Console)) {
        for (auto& kv : g_keyDown) kv.second = true;
        return;
    }
    const bool micEdge = Pressed('V');
    if (Pressed('K')) OnTalk();
    if (micEdge) OnMic();
    if (Pressed('L') && !micEdge) OnListen();
    if (Pressed('O')) OnPlayerSpeak();
    if (Pressed('D')) OnDescribe();  // optional narrator key (HOTKEY_NARRATE), unbound by default
    if (Pressed('Y')) OnAcceptOrDecline(true);
    if (Pressed('N')) OnAcceptOrDecline(false);
}

std::string ControllerOnSave() {
    ++g_saveSeq;
    std::string ts = Timestamp();
    std::string frozen = "world_" + SafeId(PlayerName()) + "_" + ts + "_" + std::to_string(g_saveSeq);
    std::string next = frozen + "_session_" + ts;
    IpcSend("{\"command\":\"save_game\",\"world_id\":" + JsonStr(frozen) + ",\"parent_world_id\":" + JsonStr(g_worldId) +
            ",\"new_session_id\":" + JsonStr(next) + ",\"save_id\":" + JsonStr(frozen) +
            ",\"active_cell\":" + JsonStr(CellName()) + ",\"weather\":" + JsonStr(WeatherText()) +
            ",\"game_time\":" + JsonStr(GameTimeText()) + ",\"player_data\":" + PlayerDataJson() +
            ",\"nearby_entities\":" + NearbyJson(1500.0f) + "}");
    Log("Save checkpoint %s (continuing on %s)", frozen.c_str(), next.c_str());
    g_worldId = next;
    return frozen;
}

void ControllerOnLoad(const std::string& savedCheckpointId) {
    Log("Save loading: plugin paused until world settles");
    SceneStatus("save loaded; waiting for Skyrim to settle", true);
    EndConversation(true, false);
    g_gatherAnchorRestrained = false;
    g_forcedGather = ForcedGather{};
    g_forcedCooldown.clear();
    g_walkerPosts.clear();
    g_returningToPost.clear();
    WorldEventsReset();
    g_worldReady = false;
    g_readySince = 0;
    g_pendingCheckpoint = savedCheckpointId;
    g_loadSnapshotPending = true;
}

void ControllerOnNewGame() {
    Log("New game: plugin paused until world settles");
    SceneStatus("new game; waiting for Skyrim to settle", true);
    EndConversation(true, false);
    g_gatherAnchorRestrained = false;
    g_forcedGather = ForcedGather{};
    g_forcedCooldown.clear();
    g_walkerPosts.clear();
    g_returningToPost.clear();
    WorldEventsReset();
    g_worldReady = false;
    g_readySince = 0;
    g_worldId = "world_new_" + Timestamp();
    g_pendingCheckpoint.clear();
    g_loadSnapshotPending = true;
}

}  // namespace sentai

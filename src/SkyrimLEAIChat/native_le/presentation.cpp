#include "presentation.h"

#include <windows.h>
#include <mmsystem.h>

#include <cstring>
#include <deque>
#include <algorithm>

#include "common.h"
#include "game_state.h"
#include "npc_voice.h"

#pragma comment(lib, "winmm.lib")

namespace sentai {

namespace {

struct Line {
    LineSpec spec;
    std::uint32_t ticket = 0;
    std::uint64_t queuedAt = 0;
    std::string prepareError;  // why no voice slot was prepared, captured when queued
    std::uint64_t busySince = 0;  // when this line started waiting for its speaker to finish
};

constexpr std::uint64_t kMaxVoiceWaitMs = 100000;
constexpr std::uint64_t kMaxSpeakerBusyWaitMs = 4000;
#if defined(SENTAI_FO4_VOICE_GATE)
// Fallout 4 only (defined by Fallout4AIChat\build.bat).  Skyrim compiles its original delivery code.
constexpr std::uint64_t kSayRetryGapMs = 400;
constexpr int kSkyrimMaxSayAttempts = 6;  // actors without a voice gate: Say + 5 retries, 400 ms apart
constexpr int kFo4MaxSayAttempts = 3;     // re-sent only when the engine visibly did not take it
constexpr std::uint64_t kTalkAnimVoiceTimeoutMs = 2500;  // longest wait for StartPCapVoice
#endif

std::deque<Line> g_lines;
std::uint64_t g_lineMinEndAt = 0;
std::uint64_t g_lineEndsAt = 0;
std::uint64_t g_lineStartedAt = 0;
std::uint64_t g_lastSubtitleRefreshAt = 0;
std::uint64_t g_lastSayAttemptAt = 0;
#if defined(SENTAI_FO4_VOICE_GATE)
int g_sayAttempts = 0;            // Say calls made for the active line
bool g_gateSeenWaiting = false;   // the engine took the line and started its talk animation
std::uint64_t g_gateWaitSince = 0;
#else
int g_sayRetriesLeft = 0;
#endif
bool g_sayConfirmedTalking = false;
std::uint32_t g_activeTicket = 0;
bool g_activeToPlayer = false;
double g_activeSecs = 0.0;
bool g_lineActive = false;
std::uint32_t g_lastSpeaker = 0;
std::string g_activeSpeaker;
std::string g_activeText;
std::string g_activeAudio;

double EstimateSeconds(const std::string& text) {
    double words = 1.0;
    for (char c : text) words += (c == ' ') ? 1.0 : 0.0;
    return words * 0.38 + 0.8;
}

bool ShowSubtitleLine(const std::string& speaker, const std::string& text) {
    g_activeSpeaker = speaker; g_activeText = text;
    const bool displayed=EngineSetHudSubtitle(speaker, text);
    if (!displayed) Log("Subtitle route failed speaker=%s text=%s", speaker.c_str(), text.c_str());
    return displayed;
}

bool PlayFromSpeakers(const std::string& audio) {
    std::string path = GameRoot() + "Data\\";
    for (char c : audio) path += (c == '/') ? '\\' : c;
    if (!PlaySoundA(path.c_str(), nullptr, SND_FILENAME | SND_ASYNC | SND_NODEFAULT)) {
        Log("Speaker WAV playback failed for %s", path.c_str());
        return false;
    }
    Log("Speaker WAV playback started for %s", path.c_str());
    return true;
}

void ReportVoiceError(const std::string& speaker, const std::string& reason) {
    static std::uint64_t s_lastHud = 0;
    Log("NPC voice ERROR: no in-game voice for %s: %s", speaker.empty() ? "(unnamed speaker)" : speaker.c_str(),
        reason.c_str());
    const std::uint64_t now = NowMs();
    if (now - s_lastHud >= 10000) {
        s_lastHud = now;
        HudMessage("Sentient voice error: " + reason, 4.0f);
    }
}

#if defined(SENTAI_FO4_VOICE_GATE)
const char* GateName(VoiceGate gate) {
    return gate == VoiceGate::Open ? "open" : gate == VoiceGate::Waiting ? "waiting" : "n/a";
}

// FO4: a voice gate left closed (talk animation interrupted, or restored that way from a save)
// makes the engine silently ignore Say, so reopen it the way the StartPCapVoice handler does.
void ReopenStuckVoiceGate(std::uint32_t speaker, std::uint32_t ticket, const char* when) {
    if (EngineVoiceGate(speaker) != VoiceGate::Waiting || EngineSpeakerBusy(speaker)) return;
    if (EngineReopenVoiceGate(speaker)) {
        Log("NPC voice: speaker %08X voice gate was stuck closed %s; reopened ticket=%u",
            static_cast<unsigned>(speaker), when, static_cast<unsigned>(ticket));
    }
}

// Time the line from when its voice actually starts, so the next line never cuts off its end.
void AnchorLineTiming(std::uint64_t now) {
    g_lineStartedAt = now;
    g_lineMinEndAt = now + static_cast<std::uint64_t>(g_activeSecs * 1000.0) + 120;
    g_lineEndsAt = now + static_cast<std::uint64_t>(g_activeSecs * 1000.0) + 650;
    g_lastSubtitleRefreshAt = 0;
}

void SayActiveLine(std::uint64_t now) {
    ++g_sayAttempts;
    g_lastSayAttemptAt = now;
    g_gateSeenWaiting = false;
    g_gateWaitSince = 0;
    EngineSilenceVanillaSpeech(g_lastSpeaker);
    ReopenStuckVoiceGate(g_lastSpeaker, g_activeTicket, "before a retry");
    if (NpcVoiceSpeak(g_activeTicket, g_lastSpeaker, g_activeToPlayer)) AnchorLineTiming(now);
}

void ConfirmOrRetrySay(std::uint64_t now) {
    const std::uint64_t sinceAttempt = now - g_lastSayAttemptAt;
    const VoiceGate gate = EngineVoiceGate(g_lastSpeaker);
    if (gate == VoiceGate::Waiting && !g_gateSeenWaiting) {
        g_gateSeenWaiting = true;
        g_gateWaitSince = now;
    }
    if (sinceAttempt >= 220 && EngineSpeakerBusy(g_lastSpeaker)) {
        g_sayConfirmedTalking = true;
        if (gate != VoiceGate::Unknown) {
            Log("NPC voice: speaker %08X talking %llums after Say (attempt %d%s) ticket=%u",
                static_cast<unsigned>(g_lastSpeaker), static_cast<unsigned long long>(sinceAttempt), g_sayAttempts,
                g_gateSeenWaiting ? ", started by its talk animation" : "", static_cast<unsigned>(g_activeTicket));
            if (sinceAttempt > kSayRetryGapMs) AnchorLineTiming(now);
        }
        return;
    }
    if (gate == VoiceGate::Waiting) {
        // The engine took the line; its talk animation will start the voice.  Another Say now would
        // first stop this line (Actor::vf61) and then be ignored by the closed gate.
        if (now - g_gateWaitSince < kTalkAnimVoiceTimeoutMs) return;
        Log("NPC voice: speaker %08X talk animation did not start the voice within %llums (attempt %d) ticket=%u",
            static_cast<unsigned>(g_lastSpeaker), static_cast<unsigned long long>(now - g_gateWaitSince),
            g_sayAttempts, static_cast<unsigned>(g_activeTicket));
        EngineReopenVoiceGate(g_lastSpeaker);
        if (g_sayAttempts < kFo4MaxSayAttempts) {
            SayActiveLine(now);
        } else {
            g_sayConfirmedTalking = true;
            AnchorLineTiming(now);
            ReportVoiceError(g_activeSpeaker, "the NPC's talk animation never started the voice");
        }
        return;
    }
    if (sinceAttempt < kSayRetryGapMs) return;
    const int maxAttempts = gate == VoiceGate::Unknown ? kSkyrimMaxSayAttempts : kFo4MaxSayAttempts;
    if (g_sayAttempts < maxAttempts) {
        Log("NPC voice: speaker %08X not talking %llums after Say; retry (%d left) ticket=%u gate=%s",
            static_cast<unsigned>(g_lastSpeaker), static_cast<unsigned long long>(sinceAttempt),
            maxAttempts - g_sayAttempts - 1, static_cast<unsigned>(g_activeTicket), GateName(gate));
        SayActiveLine(now);
        return;
    }
    g_sayConfirmedTalking = true;
    ReportVoiceError(g_activeSpeaker, gate == VoiceGate::Unknown
                                          ? "the engine refused Say across 6 attempts over 2.4 s"
                                          : "the engine ignored Say 3 times while its voice gate was open");
}
#endif  // SENTAI_FO4_VOICE_GATE

void BeginLine(const Line& line) {
    const LineSpec& s = line.spec;
    double secs = s.seconds > 0.2 ? s.seconds : EstimateSeconds(s.text);
    const double wavSecs = line.ticket ? NpcVoiceDurationSeconds(line.ticket) : 0.0;
    if (wavSecs > secs) secs = wavSecs;
    bool started3dSay = false;
    if (!s.audioFile.empty()) {
        if ((s.speaker.empty() && !s.speakerRefId) || s.fromPlayer) {
            // Narration ("Narrator"/"Scene" lines) has no actor to voice it; the generated WAV is its route.
            Log("Begin line audio route=narration_wav ticket=0");
            PlayFromSpeakers(s.audioFile);
        } else {
            // Prefer native 3D speech. Keep the generated WAV for failed delivery.
            std::string error;
            bool fromNpc = false;
            if (!s.speakerRefId) {
                error = "could not match the speaker to a nearby actor";
            } else if (!line.ticket) {
                error = !s.voiceTypeId ? "the speaker has no voice type"
                                       : (line.prepareError.empty() ? NpcVoiceLastError() : line.prepareError);
            } else {
                const SlotState state = NpcVoiceState(line.ticket);
                if (state == SlotState::Pending) error = "the voice files were still not ready after 100 s";
                else if (state == SlotState::Failed) error = "copying the voice files into Sound\\Voice\\Sentient.esp failed";
                else {
                    bool fighting = s.combatSpeech || s.lossReaction;
                    for (const auto& actor : NearbyActors(3000.0f, 96))
                        if (actor.refId == s.speakerRefId && actor.ref && InCombat(actor.ref)) fighting = true;
                    if (!fighting) EngineSilenceVanillaSpeech(s.speakerRefId);
#if defined(SENTAI_FO4_VOICE_GATE)
                    ReopenStuckVoiceGate(s.speakerRefId, line.ticket, "before its line");
#endif
                    OnSceneLineStarted(s.speakerRefId);
                    if (!(fromNpc = NpcVoiceSpeak(line.ticket, s.speakerRefId, s.toPlayer))) error = NpcVoiceLastError();
                }
            }
            if (fromNpc) {
                started3dSay = true;
                Log("Begin line audio route=npc_3d_say speaker=%s ticket=%u dur=%.2fs",
                    s.speaker.c_str(), static_cast<unsigned>(line.ticket), secs);
            } else {
                if (s.speakerRefId && PlayFromSpeakers(s.audioFile))
                    Log("NPC voice: WAV recovery for %s (%s)", s.speaker.c_str(), error.c_str());
                else ReportVoiceError(s.speaker, error);
            }
        }
    }
    if (ShowSubtitleLine(s.speaker, s.text) && !s.hudBatchId.empty()) OnHudReceiptDisplayed(s);
    if (s.speakerRefId) g_lastSpeaker = s.speakerRefId;
    g_lineStartedAt = NowMs();
    g_lastSubtitleRefreshAt = g_lineStartedAt;
    g_lastSayAttemptAt = g_lineStartedAt;
    g_activeAudio = s.audioFile;
    g_activeTicket = started3dSay ? line.ticket : 0;
    g_activeToPlayer = s.toPlayer;
    g_activeSecs = secs;
    g_sayConfirmedTalking = !started3dSay;
#if defined(SENTAI_FO4_VOICE_GATE)
    g_sayAttempts = started3dSay ? 1 : 0;
    g_gateSeenWaiting = false;
    g_gateWaitSince = 0;
#else
    g_sayRetriesLeft = g_sayConfirmedTalking ? 0 : 1;
#endif
    // Finish cleanly once the WAV duration + 120 ms breath has elapsed AND IsTalking is false (capped at +650 ms).
    g_lineMinEndAt = g_lineStartedAt + static_cast<std::uint64_t>(secs * 1000.0) + 120;
    g_lineEndsAt = g_lineStartedAt + static_cast<std::uint64_t>(secs * 1000.0) + 650;
    g_lineActive = true;
}

}  // namespace

void HudMessage(const std::string& text, float seconds) {
    if (text.empty()) return;
    EngineHudMessage(text, seconds);
}

void QueueLine(const LineSpec& spec) {
    if (spec.text.empty()) return;
    Line line;
    line.spec = spec;
    line.queuedAt = NowMs();
    if (!spec.audioFile.empty() && spec.speakerRefId && spec.voiceTypeId) {
        line.ticket = NpcVoicePrepare(spec.audioFile, spec.voiceTypeId);
        if (!line.ticket) line.prepareError = NpcVoiceLastError();
    }
    Log("Queue line: speaker=%s text=%.120s audio=%s ref=%08X voice=%08X ticket=%u",
        spec.speaker.c_str(), spec.text.c_str(), spec.audioFile.empty() ? "-" : spec.audioFile.c_str(),
        static_cast<unsigned>(spec.speakerRefId), static_cast<unsigned>(spec.voiceTypeId),
        static_cast<unsigned>(line.ticket));
    g_lines.push_back(line);
}

void QueueLine(const std::string& speaker, const std::string& text, const std::string& audioFile, double seconds) {
    LineSpec s;
    s.speaker = speaker;
    s.text = text;
    s.audioFile = audioFile;
    s.seconds = seconds;
    QueueLine(s);
}

void StopAllLines() {
    g_lines.clear();
    g_lineActive = false;
    g_activeSpeaker.clear();
    g_activeText.clear();
    EngineSetHudSubtitle("", "");
    PlaySoundA(nullptr, nullptr, 0);
}

bool LinesPlaying() { return g_lineActive || !g_lines.empty(); }

double CurrentLineSecondsLeft() {
    if (!g_lineActive) return 0.0;
    std::uint64_t now = NowMs();
    return now >= g_lineEndsAt ? 0.0 : static_cast<double>(g_lineEndsAt - now) / 1000.0;
}

std::uint32_t LastSpeakerRefId() { return g_lastSpeaker; }

std::size_t QueuedLines() { return g_lines.size(); }

void ResumeQueuedLines(std::uint64_t gap) {
    const auto now = NowMs();
    for (auto& line : g_lines) {
        line.queuedAt += (std::min)(gap, now - line.queuedAt);
        line.busySince = 0;
    }
    // Avoid replaying a native line that already finished during a suspended frame loop.
    if (g_lineActive && g_activeTicket && now >= g_lineEndsAt) g_activeTicket = 0;
}

void PresentationTick() {
    const std::uint64_t nowTick = NowMs();
    static std::uint64_t nextRepair = 0, clearUntil = 0;
    if (nowTick >= nextRepair && !IsMenuOpenKind(MenuKind::Dialogue)) {
        nextRepair = nowTick + 50;
        if (g_lineActive && g_activeTicket) {
            RepairVoiceSubtitle(g_activeSpeaker, g_activeText);
            clearUntil = nowTick + 1200;
        } else if (!g_lineActive && nowTick < clearUntil) {
            RepairVoiceSubtitle("", "");
        }
    }
#if defined(SENTAI_FO4_VOICE_GATE)
    // A line whose talk animation has not started its voice yet stays current; ending it here
    // would let the next line's Say stop it before it is ever heard.
    const bool awaitingVoice = g_lineActive && !g_sayConfirmedTalking && g_gateSeenWaiting;
    const bool stillWithinLine = awaitingVoice ||
                                 (g_lineActive && nowTick < g_lineEndsAt &&
                                  (nowTick < g_lineMinEndAt || !g_sayConfirmedTalking ||
                                   (g_lastSpeaker && EngineSpeakerBusy(g_lastSpeaker))));
#else
    const bool pending = g_activeTicket && !g_sayConfirmedTalking;
    const bool stillWithinLine = g_lineActive && (pending ||
        (nowTick < g_lineEndsAt && (nowTick < g_lineMinEndAt ||
         (g_activeTicket && g_lastSpeaker && EngineSpeakerBusy(g_lastSpeaker)))));
#endif
    if (stillWithinLine) {
        const std::uint64_t now = nowTick;
        // Refresh HUD subtitle at 4 Hz (every 250 ms) so Skyrim's ~1 s "..." HideSubtitle cannot wipe it,
        // without spamming Scaleform every frame.
        if (!g_activeText.empty() && now - g_lastSubtitleRefreshAt >= 250) {
            g_lastSubtitleRefreshAt = now;
            EngineSetHudSubtitle(g_activeSpeaker, g_activeText);
        }
        if (!g_sayConfirmedTalking && g_activeTicket && g_lastSpeaker) {
            if (IsMenuOpenKind(MenuKind::Dialogue)) {
                g_lastSayAttemptAt = now;
                return;
            }
#if defined(SENTAI_FO4_VOICE_GATE)
            ConfirmOrRetrySay(now);
#else
            const std::uint64_t sinceAttempt = now - g_lastSayAttemptAt;
            if (EngineSpeakerBusy(g_lastSpeaker)) {
                g_sayConfirmedTalking = true;
                g_lineMinEndAt = now + static_cast<std::uint64_t>(g_activeSecs * 1000.0) + 120;
                g_lineEndsAt = g_lineMinEndAt + 530;
            } else if (sinceAttempt >= 700) {
                if (g_sayRetriesLeft > 0) {
                    --g_sayRetriesLeft;
                    g_lastSayAttemptAt = now;
                    if (NpcVoiceSpeak(g_activeTicket, g_lastSpeaker, g_activeToPlayer)) return;
                }
                Log("NPC voice: native speech unconfirmed ticket=%u; trying WAV", g_activeTicket);
                g_activeTicket = 0;
                if (PlayFromSpeakers(g_activeAudio)) {
                    g_lineMinEndAt = now + static_cast<std::uint64_t>(g_activeSecs * 1000.0) + 120;
                    g_lineEndsAt = g_lineMinEndAt;
                } else {
                    ReportVoiceError(g_activeSpeaker, "native speech and WAV recovery failed");
                }
            }
#endif
        }
        return;
    }
    if (g_lineActive) {
        g_activeSpeaker.clear();
        g_activeText.clear();
        EngineSetHudSubtitle("", "");
    }
    g_lineActive = false;
    if (g_lines.empty()) return;
    Line& next = g_lines.front();
    if (next.ticket && NpcVoiceState(next.ticket) == SlotState::Pending && NowMs() - next.queuedAt < kMaxVoiceWaitMs) {
        return;
    }
    if (next.ticket && IsMenuOpenKind(MenuKind::Dialogue)) {
        next.busySince = 0;
        return;  // Never dispatch over vanilla dialogue.
    }
    if (next.ticket && next.spec.speakerRefId && EngineSpeakerBusy(next.spec.speakerRefId)) {
        const std::uint64_t now = NowMs();
        if (!next.busySince) next.busySince = now;
        const auto wait = (next.spec.combatSpeech || next.spec.lossReaction) ? 700ULL : kMaxSpeakerBusyWaitMs;
        if (now - next.busySince < wait) return;
        Log("NPC voice: speaker %08X still talking after %llums; starting the next line now",
            static_cast<unsigned>(next.spec.speakerRefId), static_cast<unsigned long long>(now - next.busySince));
    }
    if (next.spec.speakerRefId && !next.spec.fromPlayer && !next.spec.combatSpeech && !next.spec.lossReaction) {
        // Fight lines already refuse to start once their speaker is gone. A remark has to do the same,
        // or a line queued at a door plays its subtitle in the place the player just entered.
        bool withPlayer = false;
        TESObjectREFR* player = Player();
        for (const auto& actor : NearbyActors(30000.0f, 256)) {
            if (actor.refId == next.spec.speakerRefId && actor.ref && !actor.dead && player &&
                SamePlace(actor.ref, player)) {
                withPlayer = true;
                break;
            }
        }
        if (!withPlayer) {
            Log("Line dropped: %s is no longer with the player", next.spec.speaker.c_str());
            g_lines.pop_front();
            if (g_lines.empty()) EngineSetHudSubtitle("", "");
            return;
        }
    }
    if (next.spec.combatSpeech || next.spec.lossReaction) {
        if (nowTick - next.queuedAt > 30000) {
            g_lines.pop_front();
            if (g_lines.empty()) EngineSetHudSubtitle("", "");
            return;
        }
        bool valid = false;
        for (const auto& actor : NearbyActors(1800.0f, 64))
            if (actor.refId == next.spec.speakerRefId && actor.ref && !actor.dead &&
                SamePlace(actor.ref, Player()) && (next.spec.lossReaction || InCombat(actor.ref))) valid = true;
        if (!valid) {
            g_lines.pop_front();
            if (g_lines.empty()) EngineSetHudSubtitle("", "");
            return;
        }
    }
    if (!ValidateHudReceiptLine(next.spec)) {
        const auto batch=next.spec.hudBatchId;
        g_lines.erase(std::remove_if(g_lines.begin(),g_lines.end(),[&](const Line& item){return item.spec.hudBatchId==batch;}),g_lines.end());
        Log("HUD batch cancelled: stale world or speaker"); return;
    }
    Line line = next;
    g_lines.pop_front(); BeginLine(line);
}

}  // namespace sentai

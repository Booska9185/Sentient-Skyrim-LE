#pragma once
// HUD notifications, Scaleform subtitles, and queued voice playback.

#include <cstddef>
#include <cstdint>
#include <string>

namespace sentai {

struct LineSpec {
    std::string speaker;
    std::string text;
    std::string audioFile;
    double seconds = 0.0;
    std::uint32_t speakerRefId = 0;
    std::uint32_t voiceTypeId = 0;
    bool lossReaction = false;
    bool combatSpeech = false;
    bool toPlayer = false;
    bool fromPlayer = false;  // the player's own line (O key): speakers, no actor
    std::string hudBatchId, hudWorldId, hudSpeakerId;
    int hudIndex = -1;
};

void HudMessage(const std::string& text, float seconds = 3.0f);
void QueueLine(const LineSpec& line);
void QueueLine(const std::string& speaker, const std::string& text, const std::string& audioFile, double seconds);
void StopAllLines();
bool LinesPlaying();
// Implemented in controller.cpp: re-turns conversation partners when a line
// actually starts playing (packages may have reset headings while waiting).
void OnSceneLineStarted(std::uint32_t speakerRefId);
bool ValidateHudReceiptLine(const LineSpec& line);
void OnHudReceiptDisplayed(const LineSpec& line);
double CurrentLineSecondsLeft();
std::uint32_t LastSpeakerRefId();
std::size_t QueuedLines();
void ResumeQueuedLines(std::uint64_t gap);
void PresentationTick();

}  // namespace sentai

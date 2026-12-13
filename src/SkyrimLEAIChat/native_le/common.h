#pragma once
// Shared types and helpers for Sentient Creation Engine native plugins
// (SkyrimLEAIChat.dll, SkyrimSEAIChat.dll, Fallout4AIChat.dll).

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <cstdint>
#include <string>

class TESObjectREFR;

namespace sentai {

struct NiPoint3 {
    float x = 0.0f;
    float y = 0.0f;
    float z = 0.0f;
};

struct EngineSpec {
    const char* engineTag;          // "skse", "skse64", "f4se"
    const char* xseFolder;          // "SKSE" or "F4SE"
    const char* logFileName;        // plugin log file in game root
    bool universeIsTes;             // true for Skyrim LE/SE, false for Fallout 4
    bool voiceUsesTopicPrefix;      // true: SentQ_SentTopic_<id>_1, false: <id>_1
    const char* currencyPlural;     // "septims" or "caps"
    const char* currencyItemName;   // "Gold" or "Bottle Caps"
    const char* defaultWorldName;   // "Skyrim" or "the Commonwealth"
    const char* defaultPlayerName;  // "Prisoner" or "Sole Survivor"
    const char* defaultClassName;   // "Adventurer" or "Survivor"
    const char* questToastPrefix;   // "Journal updated: " or "Your Pip-Boy has been updated: "
};

const EngineSpec& GetEngineSpec();

std::uint64_t NowMs();
std::string GameRoot();
void Log(const char* fmt, ...);

}  // namespace sentai

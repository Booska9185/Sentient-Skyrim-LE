#pragma once
// 16-slot Creation Engine voice-file router for Sentient.esp (.wav + .lip).

#include <cstdint>
#include <string>

namespace sentai {

enum class SlotState { Pending, Ready, Failed };

void NpcVoiceInit();
void NpcVoiceStop();
bool NpcVoiceAvailable();
std::uint32_t NpcVoicePrepare(const std::string& audioFileRel, std::uint32_t voiceTypeId);
SlotState NpcVoiceState(std::uint32_t ticket);
double NpcVoiceDurationSeconds(std::uint32_t ticket);
bool NpcVoiceSpeak(std::uint32_t ticket, std::uint32_t speakerRefId, bool toPlayer);
// Why the last NpcVoicePrepare/NpcVoiceSpeak call could not give a line its in-game voice.
std::string NpcVoiceLastError();

}  // namespace sentai

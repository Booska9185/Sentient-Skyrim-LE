#pragma once
// World event watcher: cell transitions, combat/deaths, barter/container diffs, quests, rest, and equipment.

#include <functional>
#include <map>
#include <string>

#include "game_state.h"

namespace sentai {

struct FightState {
    double high = 0, last = 0;
    std::uint64_t hurtUntil = 0;
    int witnessed = 0;
    ActorInfo fallen;
};
inline std::map<std::uint32_t, FightState> fights;

struct WitnessedLoss {
    ActorInfo fallen;
    std::uint32_t witness;
    std::uint64_t expires;
};
inline std::vector<WitnessedLoss> pendingLosses;

void RelabelVanillaSubtitle(const std::string& expected, const std::string& replacement);
struct WorldEventSink {
    std::function<std::string(const ActorInfo&)> label;
    std::function<void(const std::string&)> record;
    std::function<void(const DialogMenuLine&)> recordDialogue;  // vanilla dialogue -> record_dialogue
    std::function<void()> syncEnvironment;
    std::function<void()> onCellChanged;
    std::function<void(std::vector<ActorInfo>&)> syncPose;  // publishes the live map snapshot
};

void WorldEventsInit(const WorldEventSink& sink);
void WorldEventsReset();
void WorldEventsTick(bool menuMode, bool gameFocused);

}  // namespace sentai

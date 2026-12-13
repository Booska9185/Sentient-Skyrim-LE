#pragma once
// Game-specific Creation Engine adapter interface implemented per target
// (Skyrim LE 1.9.32, Skyrim SE 1.7.104, Fallout 4 1.11.240).

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

#include "common.h"

namespace sentai {

enum class MenuKind {
    Loading,
    Main,
    Barter,
    Book,
    Container,
    Console,
    Dialogue
};

struct ActorInfo {
    TESObjectREFR* ref = nullptr;
    std::uint32_t refId = 0;
    std::uint32_t baseId = 0;
    std::string name;
    std::string race;
    std::string className;
    std::string primaryFaction;
    bool female = false;
    bool creature = false;
    bool dead = false;
    bool teammate = false;
    int level = 1;
    std::uint32_t voiceTypeId = 0;
    double health = 0.0;
    double disposition = -1.0;
    float distance = 0.0f;
};

// Live map: {x,y,z,heading,cell_id,cell_name,interior,world_id,world_name} or null; nearby actors as a JSON list.
std::string PlayerPoseJson();
std::string PoseActorsJson(const std::vector<ActorInfo>& actors);

struct InvItem {
    std::uint32_t formId = 0;
    std::string id;
    std::string name;
    int count = 0;
    bool equipped = false;
    std::string slot;
    std::string category;
};

struct QuestStage {
    const void* quest = nullptr;
    std::string name;
    int stage = 0;
};

bool EngineVerifyAddresses();
void GameStateInit();

std::string LookupItemFormId(const std::string& idOrHex);
std::string LookupItemEditorId(std::uint32_t formId);
std::string FormIdHex(std::uint32_t id);

TESObjectREFR* Player();
NiPoint3 PlayerPosition();
void SanitizePlayerTransform();
TESObjectREFR* CrosshairRef();

bool IsMenuMode();
bool IsGameMode();
bool IsMenuOpenKind(MenuKind kind);
bool IsLivingActor(TESObjectREFR* ref);
bool Describe(TESObjectREFR* ref, ActorInfo& out);

std::vector<ActorInfo> NearbyActors(float radius, std::size_t limit);
std::vector<InvItem> ActorItems(TESObjectREFR* ref);
float ActorDistance(TESObjectREFR* a, TESObjectREFR* b);
NiPoint3 ActorPosition(TESObjectREFR* ref);
float ActorHeading(TESObjectREFR* ref);
bool EngineSetSceneDontMove(std::uint32_t refId, bool hold);
bool EngineStartSceneHold(std::uint32_t refId);
void EngineEndSceneHold(std::uint32_t refId);
TESObjectREFR* NearestActor(float radius);

std::string CellName();
std::string PlayerName();
std::string ActivePlayerNoteName();
std::uint32_t FindFaction(TESObjectREFR* ref, const std::string& key, std::string& nameOut, int& rankOut);
std::string WeatherText();

std::string PlayerDataJson();
std::string TargetDataJson(const ActorInfo& actor);
std::string NearbyJson(float radius);

bool HasLineOfSight(TESObjectREFR* from, TESObjectREFR* to);
bool Detects(TESObjectREFR* who, TESObjectREFR* target);
bool InCombat(TESObjectREFR* ref);
bool WeaponOut(TESObjectREFR* ref);
bool Sneaking(TESObjectREFR* ref);
bool Talking(TESObjectREFR* ref);
// Creation Engine activity helpers used by the social scene director.  Sitting actors can
// remain the conversation anchor instead of being pulled out of furniture; sleeping actors
// are never selected for an automatic scene.
bool Sleeping(TESObjectREFR* ref);
bool UsingFurniture(TESObjectREFR* ref);
bool SameInteriorCell(TESObjectREFR* a, TESObjectREFR* b);
bool SamePlace(TESObjectREFR* a, TESObjectREFR* b);
double GameHour();
std::string GameTimeText();
const void* PlayerCellPtr();

std::string RefKind(TESObjectREFR* ref, std::string& displayName);
std::vector<QuestStage> RunningQuestStages();

float* FindSentientGlobal(std::uint32_t* outModIndex, std::uint32_t* outTopicFormId);
bool EngineSpeakTopic(std::uint32_t speakerRefId, std::uint32_t topicFormId, bool toPlayer);
// Stop any active vanilla scene or standalone vanilla voice line on this actor so Sentient
// dialogue can speak cleanly without vanilla lines talking over or locking the actor.
void EngineSilenceVanillaSpeech(std::uint32_t speakerRefId);
// True while this actor takes part in a vanilla (quest) scene, or when the game's scene getter cannot be
// verified.  Skyrim SE and Fallout 4 only: the controller calls it only when SENTAI_SCENE_HOLD is defined,
// so the Skyrim LE adapter does not implement it.
bool EngineInVanillaScene(std::uint32_t refId);
// True while the engine is still voicing a dialogue line for this actor; the next native Say
// waits for it, because the engine ignores a Say that arrives while the actor is still talking.
bool EngineSpeakerBusy(std::uint32_t speakerRefId);
// Fallout 4 starts a voiced line in two phases: Say starts the talk (performance-capture)
// animation and closes this gate, then the animation's StartPCapVoice event plays the voice and
// reopens it.  While the gate is closed the engine silently ignores every further Say, and any new
// Say first stops the actor's pending line, so a line must never be re-sent while it is Waiting.
// The gate is saved with the game.  Implemented by the Fallout 4 port only; presentation.cpp uses
// it only when SENTAI_FO4_VOICE_GATE is defined (Fallout4AIChat\build.bat), so Skyrim never calls it.
enum class VoiceGate { Unknown, Open, Waiting };
VoiceGate EngineVoiceGate(std::uint32_t speakerRefId);
// Reopen a gate left closed by a talk animation that never fired its voice event (or restored
// closed from a save), exactly as the engine's StartPCapVoice handler does.  True if it was reset.
bool EngineReopenVoiceGate(std::uint32_t speakerRefId);
bool EngineRunConsoleCommand(const char* command, std::uint32_t targetRefId = 0);
void EnginePrepareNpcApproach();
bool EngineStartNpcApproach(std::uint32_t walkerId, std::uint32_t anchorId);
void EngineEndNpcApproach(std::uint32_t walkerId);
bool EngineTurnActorToward(const ActorInfo& actor, const ActorInfo& partner);
std::uint32_t EngineCurrentPackageId(std::uint32_t actorId);
void EngineHudMessage(const std::string& text, float seconds);
bool EngineEnemyTarget(ActorInfo& actor);
void EngineUpdateCrosshairName(std::uint32_t refId, const std::string& vanillaName, const std::string& customName, bool enemy = false);
void RepairVoiceSubtitle(const std::string& speaker, const std::string& text);
bool EngineSetHudSubtitle(const std::string& speaker, const std::string& text);
// The line now on the HUD subtitle when Sentient did not put it there. Each game proves its read-back path at
// runtime first: right after Sentient shows its own subtitle the read must return exactly that text, otherwise
// vanilla dialogue capture stays off (logged once).
bool EngineReadHudSubtitle(std::string& speaker, std::string& text);

// One vanilla line an NPC says in the game's own dialogue (recorded into Sentient memory).
struct DialogMenuLine {
    std::uint32_t speakerRefId = 0;
    std::uint32_t speakerBaseId = 0;
    std::string speakerName;
    std::string prompt;
    std::string response;
};

}  // namespace sentai

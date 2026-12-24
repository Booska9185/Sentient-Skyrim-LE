// SkyrimLEAIChat - Read-only game state, Scaleform subtitle, console, and native Say bridge
// Target: TESV.exe 1.9.32.0 (32-bit x86), SKSE 1.07.03.
// Evidence: skyrim_le / skyrim-le-1.9.32 (snapshot b7c22a6d1394ce5606ed3dc2) + tools/skse-src-1.07.03.

#include "game_state.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <map>
#include <set>
#include <sstream>

#include "common.h"
#include "json_lite.h"

namespace sentai {

namespace {

namespace addr {
constexpr std::uintptr_t kLookupFormByID = 0x00451A30;
constexpr std::uintptr_t kLookupREFRByHandle = 0x004A9180;
constexpr std::uintptr_t kDataHandlerPtr = 0x012E2CB8;        // skse/GameData.cpp:7
constexpr std::uintptr_t kThePlayerPtr = 0x01B2E8E4;
constexpr std::uintptr_t kCrosshairHolderPtr = 0x01B115D8;
constexpr std::uintptr_t kProcessListsPtr = 0x012E32E8;
constexpr std::uintptr_t kMenuManagerPtr = 0x012E3548;
constexpr std::uintptr_t kUIStringHolderPtr = 0x012E35E0;
constexpr std::uintptr_t kMenuManagerIsMenuOpen = 0x00A5CE90;
constexpr std::uintptr_t kPapyrusSay = 0x0090D900;
constexpr std::uintptr_t kPapyrusSceneStop = 0x008ED1F0;
constexpr std::uintptr_t kPapyrusGetCurrentScene = 0x00902D30;
constexpr std::uintptr_t kHudNotification = 0x008997A0;
constexpr std::uintptr_t kCmdGetActorValueEval = 0x00506720;       // functions_index.csv:6095 [high, reviewed]
constexpr std::uintptr_t kCmdGetBaseActorValueEval = 0x005068C0;   // functions_index.csv:6098 [high, reviewed]
constexpr std::uintptr_t kLookupActorValueByName = 0x005AD5F0;     // skse/GameData.cpp:76 [high, reviewed]
constexpr std::uintptr_t kCmdGetCurrentTimeEval = 0x00506B70;
constexpr std::uintptr_t kCmdIsTalkingEval = 0x00509F60;
constexpr std::uintptr_t kActorHasPerk = 0x006AA190;               // skse/GameReferences.h:475 + functions_index.csv:15027
constexpr std::uintptr_t kPapyrusActorSetDontMove = 0x008DAD20;  // functions_index.csv: Actor::SetDontMove
constexpr std::uintptr_t kPapyrusActorGetLevel = 0x008DAF60;
constexpr std::uintptr_t kPapyrusActorIsDead = 0x008DA830;
constexpr std::uintptr_t kPapyrusActorIsInCombat = 0x008DB020;
constexpr std::uintptr_t kPapyrusActorIsWeaponDrawn = 0x008DC060;
constexpr std::uintptr_t kActorIsSneaking = 0x004D9290;
constexpr std::uintptr_t kPapyrusActorGetSitState = 0x008DA8E0;   // functions_index.csv: Actor::GetSitState
constexpr std::uintptr_t kPapyrusActorGetSleepState = 0x008DA920; // functions_index.csv: Actor::GetSleepState
constexpr std::uintptr_t kPapyrusQuestGetAlias = 0x009152C0;
constexpr std::uintptr_t kPapyrusQuestIsRunning = 0x00915930;
constexpr std::uintptr_t kPapyrusAliasForceRefTo = 0x008EC100;
constexpr std::uintptr_t kPapyrusAliasClear = 0x008EC140;
constexpr std::uintptr_t kPapyrusAliasGetReference = 0x008EC3C0;
constexpr std::uintptr_t kPapyrusPlaceAtMe = 0x0090D1D0;           // functions_index.csv: PlaceAtMe_Native
constexpr std::uintptr_t kPapyrusSetPosition = 0x00909E40;         // functions_index.csv: ObjectReference::SetPosition
constexpr std::uintptr_t kPapyrusGetCurrentPackage = 0x008DB4C0;   // functions_index.csv: Actor::GetCurrentPackage
constexpr std::uintptr_t kPapyrusGetRelRank = 0x008DB8C0;
constexpr std::uintptr_t kPapyrusFactionGetCrimeGold = 0x008FB050; // functions_index.csv:26392 [high, reviewed]
constexpr std::uintptr_t kPapyrusFormPlayerKnows = 0x008FCCF0;     // functions_index.csv:26449 [high, reviewed]
constexpr std::uintptr_t kPapyrusQuestGetStageId = 0x009152D0;     // functions_index.csv:27097 [high, reviewed]
constexpr std::uintptr_t kPapyrusQuestIsActive = 0x009152E0;       // functions_index.csv:27098 [high, reviewed]
constexpr std::uintptr_t kPapyrusQuestIsCompleted = 0x009152F0;    // functions_index.csv:27099 [high, reviewed]
constexpr std::uintptr_t kPapyrusGetWeather = 0x00918090;
constexpr std::uintptr_t kRefGetReferenceName = 0x004DE820;
constexpr std::uintptr_t kRefGetWorldspace = 0x004D5EB0;
constexpr std::uintptr_t kScriptCtor = 0x005140C0;
constexpr std::uintptr_t kScriptMarkTemp = 0x00451D20;
constexpr std::uintptr_t kScriptSetText = 0x00514420;
constexpr std::uintptr_t kScriptCompileAndRun = 0x00515D60;
constexpr std::uintptr_t kScriptDtor = 0x005166B0;
constexpr std::uintptr_t kRuntimeDynamicCast = 0x00F51DAE; // skse 1.07.03 GameRTTI.cpp:3
constexpr std::uintptr_t kRttiTESForm = 0x0123B000;        // skse 1.07.03 GameRTTI.cpp:231
constexpr std::uintptr_t kRttiTESFullName = 0x0123B0D8;    // skse 1.07.03 GameRTTI.cpp:11
}  // namespace addr

enum FormType : std::uint8_t {
    kFormType_Global = 0x09,
    kFormType_Class = 0x0A,
    kFormType_Faction = 0x0B,
    kFormType_Race = 0x0E,
    kFormType_EffectSetting = 0x12,
    kFormType_Spell = 0x16,
    kFormType_ScrollItem = 0x17,
    kFormType_Activator = 0x18,
    kFormType_Armor = 0x1A,
    kFormType_Book = 0x1B,
    kFormType_Container = 0x1C,
    kFormType_Door = 0x1D,
    kFormType_Ingredient = 0x1E,
    kFormType_Light = 0x1F,
    kFormType_Misc = 0x20,
    kFormType_Weapon = 0x29,
    kFormType_Ammo = 0x2A,
    kFormType_NPC = 0x2B,
    kFormType_Key = 0x2D,
    kFormType_Potion = 0x2E,
    kFormType_Note = 0x30,
    kFormType_SoulGem = 0x34,
    kFormType_Weather = 0x36,
    kFormType_Cell = 0x3C,
    kFormType_REFR = 0x3D,
    kFormType_Character = 0x3E,
    kFormType_WorldSpace = 0x47,
    kFormType_Topic = 0x4B,
    kFormType_Quest = 0x4D,
    kFormType_Perk = 0x5C,
    kFormType_VoiceType = 0x62,
    kFormType_WordOfPower = 0x76,
    kFormType_Shout = 0x77,
};

constexpr std::uint32_t kAVHealthFallback = 24;
constexpr std::uint32_t kAVMagickaFallback = 25;
constexpr std::uint32_t kAVStaminaFallback = 26;
constexpr std::uint32_t kActorFlagIsPlayerTeammate = 0x04000000U;  // skse/GameReferences.h:447

using LookupFormByIDFn = void* (__cdecl*)(std::uint32_t);
using LookupREFRByHandleFn = bool (__cdecl*)(std::uint32_t*, TESObjectREFR**);
using LookupAVByNameFn = std::uint32_t (__cdecl*)(const char*);
using PapyrusSayFn = void (__cdecl*)(void*, std::uint32_t, TESObjectREFR*, void*, void*, bool);
using HudNotifFn = void (__cdecl*)(const char*, const char*, bool);
using EvalFn = bool (__cdecl*)(TESObjectREFR*, void*, void*, double*);
using ActorHasPerkFn = bool (__thiscall*)(TESObjectREFR*, void*);
using PapyrusActorBoolFn = bool (__cdecl*)(void*, std::uint32_t, TESObjectREFR*);
using PapyrusActorIntFn = int (__cdecl*)(void*, std::uint32_t, TESObjectREFR*);
using PapyrusRelRankFn = int (__cdecl*)(void*, std::uint32_t, TESObjectREFR*, TESObjectREFR*);
using PapyrusFactionIntFn = int (__cdecl*)(void*, std::uint32_t, void*);
using PapyrusFormBoolFn = bool (__cdecl*)(void*, std::uint32_t, void*);
using PapyrusQuestIntFn = int (__cdecl*)(void*, std::uint32_t, void*);
using PapyrusQuestBoolFn = bool (__cdecl*)(void*, std::uint32_t, void*);
using PapyrusGetSceneFn = void* (__cdecl*)(void*, std::uint32_t, TESObjectREFR*);
using ThisBoolFn = bool (__thiscall*)(void*);
using ThisStrFn = const char* (__thiscall*)(void*);
using ThisFormFn = void* (__thiscall*)(void*);
using IsMenuOpenFn = bool (__thiscall*)(void*, void*);

#pragma pack(push, 4)
struct GFxValueLE {
    void* objectInterface = nullptr;
    std::uint32_t type = 0;
    union {
        double number;
        bool boolean;
        const char* string;
        void* obj;
    } data{};
};
#pragma pack(pop)
static_assert(sizeof(GFxValueLE) == 0x10, "GFxValueLE size");

#pragma warning(disable : 5046)
class GFxMovieViewLE {
public:
    virtual ~GFxMovieViewLE();
    virtual std::uint32_t Unk_01();
    virtual std::uint32_t Unk_02();
    virtual std::uint32_t Unk_03();
    virtual void GotoFrame(std::uint32_t idx);
    virtual bool GotoLabeledFrame(const char* label, std::uint32_t unk);
    virtual void SetPause(std::uint32_t pause);
    virtual std::uint32_t GetPause();
    virtual void Unk_08(std::uint32_t unk);
    virtual std::uint32_t Unk_09();
    virtual bool Unk_0A();
    virtual void CreateString(GFxValueLE* value, const char* str);
    virtual void CreateWideString(GFxValueLE* value, const wchar_t* str);
    virtual void CreateObject(GFxValueLE* value, const char* className, GFxValueLE* args, std::uint32_t numArgs);
    virtual void CreateArray(GFxValueLE* value);
    virtual void CreateFunction(GFxValueLE* value, void* callback, void* refcon);
    virtual void SetVariable(const char* name, GFxValueLE* value, std::uint32_t flags);
    virtual bool GetVariable(GFxValueLE* value, const char* name);
    virtual bool SetArray(std::uint32_t type, const char* name, std::uint32_t offset, void* buf, std::uint32_t len, std::uint32_t flags);
    virtual bool ResizeArray(const char* name, std::uint32_t len, std::uint32_t flags);
    virtual std::uint32_t GetArrayLen(const char* name);
    virtual bool GetArray(std::uint32_t type, const char* name, std::uint32_t offset, void* buf, std::uint32_t len);
    virtual bool Invoke(const char* name, GFxValueLE* result, GFxValueLE* args, std::uint32_t numArgs);
    virtual bool Invoke(const char* name, GFxValueLE* result, const char* fmt, ...);
    virtual bool Invoke_v(const char* name, GFxValueLE* result, const char* fmt, va_list args);
};

struct PerkEntryDef {
    std::string plugin;
    std::uint32_t localId = 0;
    std::string edid;
    std::string name;
    std::string skill;
};

struct ShoutEntryDef {
    std::string plugin;
    std::uint32_t localId = 0;
    std::string edid;
    std::string name;
};

struct HoldCrimeDef {
    std::string plugin;
    std::uint32_t localId = 0;
    std::string hold;
    std::string capital;
    std::string banner;
};

struct SkillSpec {
    const char* avName;
    const char* displayName;
    const char* group;
    std::uint32_t fallbackCode;
    std::uint32_t resolvedCode;
};

SkillSpec g_skills[] = {
    {"OneHanded", "One-Handed", "Warrior", 6, 0xFFFFFFFFU},
    {"TwoHanded", "Two-Handed", "Warrior", 7, 0xFFFFFFFFU},
    {"Marksman", "Archery", "Warrior", 8, 0xFFFFFFFFU},
    {"Block", "Block", "Warrior", 9, 0xFFFFFFFFU},
    {"Smithing", "Smithing", "Warrior", 10, 0xFFFFFFFFU},
    {"HeavyArmor", "Heavy Armor", "Warrior", 11, 0xFFFFFFFFU},
    {"LightArmor", "Light Armor", "Thief", 12, 0xFFFFFFFFU},
    {"Pickpocket", "Pickpocket", "Thief", 13, 0xFFFFFFFFU},
    {"Lockpicking", "Lockpicking", "Thief", 14, 0xFFFFFFFFU},
    {"Sneak", "Sneak", "Thief", 15, 0xFFFFFFFFU},
    {"Alchemy", "Alchemy", "Thief", 16, 0xFFFFFFFFU},
    {"Speechcraft", "Speech", "Thief", 17, 0xFFFFFFFFU},
    {"Alteration", "Alteration", "Mage", 18, 0xFFFFFFFFU},
    {"Conjuration", "Conjuration", "Mage", 19, 0xFFFFFFFFU},
    {"Destruction", "Destruction", "Mage", 20, 0xFFFFFFFFU},
    {"Illusion", "Illusion", "Mage", 21, 0xFFFFFFFFU},
    {"Restoration", "Restoration", "Mage", 22, 0xFFFFFFFFU},
    {"Enchanting", "Enchanting", "Mage", 23, 0xFFFFFFFFU},
};

std::map<std::string, std::string> g_itemFormByEdid;
std::map<std::string, std::string> g_itemEdidByHex;
std::map<std::uint32_t, std::string> g_voiceEdidByLocal;
std::map<std::string, std::string> g_questTitleByPluginLocal;
std::vector<PerkEntryDef> g_perkDefs;
std::vector<ShoutEntryDef> g_shoutDefs;
std::vector<HoldCrimeDef> g_holdDefs;
bool g_tablesLoaded = false;
bool g_avsResolved = false;

std::uint32_t g_avHealth = kAVHealthFallback;
std::uint32_t g_avMagicka = kAVMagickaFallback;
std::uint32_t g_avStamina = kAVStaminaFallback;
std::uint32_t g_avDragonSouls = 0xFFFFFFFFU;
std::uint32_t g_avCarryWeight = 0xFFFFFFFFU;
std::uint32_t g_avInventoryWeight = 0xFFFFFFFFU;

bool g_okLookupAV = false;
bool g_okGetAV = false;
bool g_okGetBaseAV = false;
bool g_okHasPerk = false;
bool g_okCrimeGold = false;
bool g_okPlayerKnows = false;
bool g_okGetCurrentScene = false;
bool g_okQuestStage = false;
bool g_okQuestActive = false;
bool g_okQuestCompleted = false;

NiPoint3 g_lastGoodPlayerPos{};
bool g_haveLastGoodPlayerPos = false;

bool BytesMatch(std::uintptr_t address, const std::uint8_t* expected, std::size_t len) noexcept {
    __try {
        return std::memcmp(reinterpret_cast<const void*>(address), expected, len) == 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

std::string SafeStr(const char* p) {
    std::string out;
    if (!p) return out;
    try {
        for (int i = 0; i < 256 && p[i]; ++i) out += p[i];
    } catch (...) {
        out.clear();
    }
    return out;
}

std::string LowerAscii(std::string s) {
    for (char& c : s) c = static_cast<char>(tolower(static_cast<unsigned char>(c)));
    return s;
}

void* LookupForm(std::uint32_t formId) {
    if (!formId) return nullptr;
    try {
        return reinterpret_cast<LookupFormByIDFn>(addr::kLookupFormByID)(formId);
    } catch (...) {
        return nullptr;
    }
}

std::uint32_t FormIdOf(const void* form) {
    if (!form) return 0;
    return *reinterpret_cast<const std::uint32_t*>(static_cast<const std::uint8_t*>(form) + 0x0C);
}

std::uint8_t FormTypeOf(const void* form) {
    if (!form) return 0;
    return *reinterpret_cast<const std::uint8_t*>(static_cast<const std::uint8_t*>(form) + 0x12);
}

std::string FormFullName(void* form) {
    if (!form) return "";
    try {
        // In TESV.exe 1.9.32, TESForm::GetFullName (vtbl[0x2C]) returns nullptr on item/faction/quest forms;
        // match SKSE 1.07.03 PapyrusForm::GetName / TESV GetName (0x00452300) via Runtime_DynamicCast to TESFullName.
        using RuntimeDynamicCastFn = void* (__cdecl*)(void*, std::uint32_t, const void*, const void*, std::uint32_t);
        auto dynCast = reinterpret_cast<RuntimeDynamicCastFn>(addr::kRuntimeDynamicCast);
        if (void* full = dynCast(form, 0, reinterpret_cast<const void*>(addr::kRttiTESForm),
                                 reinterpret_cast<const void*>(addr::kRttiTESFullName), 0)) {
            const char* direct = *reinterpret_cast<const char* const*>(static_cast<const std::uint8_t*>(full) + 0x04);
            std::string out = SafeStr(direct);
            if (!out.empty()) return out;
            void** fvtbl = *reinterpret_cast<void***>(full);
            if (fvtbl && fvtbl[5]) {
                out = SafeStr(reinterpret_cast<ThisStrFn>(fvtbl[5])(full));
                if (!out.empty()) return out;
            }
        }
        void** vtbl = *reinterpret_cast<void***>(form);
        auto fn = reinterpret_cast<ThisStrFn>(vtbl[0x2C]);
        return SafeStr(fn(form));
    } catch (...) {
        return "";
    }
}

std::string FormEditorId(void* /*form*/) { return ""; }

// Resolve loaded plugin mod index (0..0xFE, or 0xFF if unloaded) from SKSE DataHandler::modList (+0x694).
std::uint8_t LookupLoadedModIndex(const std::string& pluginName) {
    if (pluginName.empty()) return 0xFF;
    try {
        const auto* dh = *reinterpret_cast<const std::uint8_t* const*>(addr::kDataHandlerPtr);
        if (!dh) return 0xFF;
        const std::uint32_t count = *reinterpret_cast<const std::uint32_t*>(dh + 0x69C);
        auto* const* mods = reinterpret_cast<const std::uint8_t* const*>(dh + 0x6A0);
        for (std::uint32_t i = 0; mods && i < count && i < 0xFF; ++i) {
            const std::uint8_t* mod = mods[i];
            if (!mod) continue;
            const char* name = reinterpret_cast<const char*>(mod + 0x020);
            if (_stricmp(name, pluginName.c_str()) == 0) {
                std::uint8_t idx = mod[0x40C];
                return idx < 0xFF ? idx : static_cast<std::uint8_t>(i);
            }
        }
    } catch (...) {
    }
    return 0xFF;
}

std::uint32_t ResolvePluginFormId(const std::string& plugin, std::uint32_t localId) {
    if (!localId) return 0;
    if (plugin.empty() || _stricmp(plugin.c_str(), "Skyrim.esm") == 0) return localId & 0x00FFFFFFU;
    const std::uint8_t idx = LookupLoadedModIndex(plugin);
    if (idx >= 0xFF) return 0;
    return (static_cast<std::uint32_t>(idx) << 24) | (localId & 0x00FFFFFFU);
}

void EnsureActorValuesResolved() {
    if (g_avsResolved) return;
    g_avsResolved = true;
    if (!g_okLookupAV) {
        for (SkillSpec& s : g_skills) s.resolvedCode = s.fallbackCode;
        return;
    }
    auto resolveOne = [](const char* name, std::uint32_t fallback) -> std::uint32_t {
        try {
            std::uint32_t id = reinterpret_cast<LookupAVByNameFn>(addr::kLookupActorValueByName)(name);
            return id < 164U ? id : fallback;
        } catch (...) {
            return fallback;
        }
    };
    g_avHealth = resolveOne("Health", kAVHealthFallback);
    g_avMagicka = resolveOne("Magicka", kAVMagickaFallback);
    g_avStamina = resolveOne("Stamina", kAVStaminaFallback);
    g_avDragonSouls = resolveOne("DragonSouls", 0xFFFFFFFFU);
    g_avCarryWeight = resolveOne("CarryWeight", 0xFFFFFFFFU);
    g_avInventoryWeight = resolveOne("InventoryWeight", 0xFFFFFFFFU);
    for (SkillSpec& s : g_skills) {
        s.resolvedCode = resolveOne(s.avName, s.fallbackCode);
    }
}

bool EvalAVCurrent(TESObjectREFR* ref, std::uint32_t avCode, double& outVal) {
    outVal = 0.0;
    if (!ref || avCode >= 164U || !g_okGetAV) return false;
    try {
        double res = 0.0;
        reinterpret_cast<EvalFn>(addr::kCmdGetActorValueEval)(ref, reinterpret_cast<void*>(static_cast<std::uintptr_t>(avCode)), &res, &res);
        if (!std::isfinite(res)) return false;
        outVal = res;
        return true;
    } catch (...) {
        return false;
    }
}

bool EvalAVBase(TESObjectREFR* ref, std::uint32_t avCode, double& outVal) {
    outVal = 0.0;
    if (!ref || avCode >= 164U || !g_okGetBaseAV) return false;
    try {
        double res = 0.0;
        reinterpret_cast<EvalFn>(addr::kCmdGetBaseActorValueEval)(ref, reinterpret_cast<void*>(static_cast<std::uintptr_t>(avCode)), &res, &res);
        if (!std::isfinite(res)) return false;
        outVal = res;
        return true;
    } catch (...) {
        return false;
    }
}

void ReleaseRefFromHandle(TESObjectREFR* ref) {
    if (!ref) return;
    try {
        auto* rc = reinterpret_cast<volatile LONG*>(reinterpret_cast<std::uint8_t*>(ref) + 0x18);
        if ((InterlockedDecrement(rc) & 0x3FF) == 0) {
            void* handleObj = reinterpret_cast<std::uint8_t*>(ref) + 0x14;
            void** vtbl = *reinterpret_cast<void***>(handleObj);
            reinterpret_cast<void (__thiscall*)(void*)>(vtbl[1])(handleObj);
        }
    } catch (...) {
    }
}

TESObjectREFR* LookupRefHandle(std::uint32_t handle) {
    if (!handle || handle == 0x00100000U || handle == 0xFFFFFFFFU) return nullptr;
    TESObjectREFR* out = nullptr;
    try {
        std::uint32_t h = handle;
        reinterpret_cast<LookupREFRByHandleFn>(addr::kLookupREFRByHandle)(&h, &out);
    } catch (...) {
        out = nullptr;
    }
    return out;
}

NiPoint3 RefPos(TESObjectREFR* ref) {
    NiPoint3 p{};
    if (!ref) return p;
    try {
        p = *reinterpret_cast<const NiPoint3*>(reinterpret_cast<const std::uint8_t*>(ref) + 0x34);
    } catch (...) {
    }
    return p;
}

void* RefBase(TESObjectREFR* ref) {
    if (!ref) return nullptr;
    try {
        return *reinterpret_cast<void* const*>(reinterpret_cast<const std::uint8_t*>(ref) + 0x24);
    } catch (...) {
        return nullptr;
    }
}

double EvalHealth(TESObjectREFR* ref) {
    EnsureActorValuesResolved();
    double res = 0.0;
    if (EvalAVCurrent(ref, g_avHealth, res)) return res;
    if (!ref) return 0.0;
    try {
        reinterpret_cast<EvalFn>(addr::kCmdGetActorValueEval)(ref, reinterpret_cast<void*>(kAVHealthFallback), &res, &res);
    } catch (...) {
        res = 0.0;
    }
    return res;
}

bool IsCarryable(std::uint8_t ft) {
    return ft == kFormType_Weapon || ft == kFormType_Armor || ft == kFormType_Misc || ft == kFormType_Book ||
           ft == kFormType_Ammo || ft == kFormType_Potion || ft == kFormType_Key || ft == kFormType_Note ||
           ft == kFormType_Ingredient || ft == kFormType_SoulGem || ft == kFormType_Light || ft == kFormType_ScrollItem;
}

const char* ItemCategoryForFormType(std::uint8_t ft, std::uint32_t formId) {
    if ((formId & 0x00FFFFFFU) == 0x0000000FU) return "Currency";
    switch (ft) {
        case kFormType_Weapon: return "Weapons";
        case kFormType_Armor: return "Apparel";
        case kFormType_Potion: return "Potions";
        case kFormType_Book:
        case kFormType_Note:
        case kFormType_ScrollItem: return "Books";
        case kFormType_Ingredient: return "Ingredients";
        case kFormType_SoulGem: return "Soul Gems";
        case kFormType_Ammo: return "Ammo";
        case kFormType_Key: return "Keys";
        default: return "Misc";
    }
}

struct BSExtraDataLE {
    void** vtbl;
    BSExtraDataLE* next;
    std::uint8_t type;
    std::uint8_t pad[3];
};

struct TListNodeLE {
    void* data;
    TListNodeLE* next;
};

BSExtraDataLE* FindExtra(const void* baseExtraList, std::uint8_t type) {
    if (!baseExtraList) return nullptr;
    try {
        auto* cur = *reinterpret_cast<BSExtraDataLE* const*>(baseExtraList);
        for (int i = 0; cur && i < 64; ++i, cur = cur->next) {
            if (cur->type == type) return cur;
        }
    } catch (...) {
    }
    return nullptr;
}

bool ExtraHasWorn(const void* baseExtraList) {
    return FindExtra(baseExtraList, 0x16) != nullptr || FindExtra(baseExtraList, 0x17) != nullptr;
}

struct FacPair {
    void* faction = nullptr;
    int rank = 0;
};

std::vector<FacPair> CollectFactions(TESObjectREFR* ref) {
    std::vector<FacPair> out;
    if (!ref) return out;
    try {
        void* base = RefBase(ref);
        if (base && FormTypeOf(base) == kFormType_NPC) {
            const auto* b = static_cast<const std::uint8_t*>(base);
            const auto* entries = *reinterpret_cast<const std::uint8_t* const*>(b + 0x4C);
            const std::uint32_t count = *reinterpret_cast<const std::uint32_t*>(b + 0x54);
            for (std::uint32_t i = 0; entries && i < count && i < 32; ++i) {
                void* fac = *reinterpret_cast<void* const*>(entries + i * 8);
                std::int8_t rank = *reinterpret_cast<const std::int8_t*>(entries + i * 8 + 4);
                if (fac && FormTypeOf(fac) == kFormType_Faction && rank >= 0) {
                    out.push_back({fac, static_cast<int>(rank)});
                }
            }
        }
    } catch (...) {
    }
    return out;
}

std::string ReadFactionsJson(TESObjectREFR* ref, bool /*isPlayer*/, std::string& primaryOut) {
    primaryOut.clear();
    auto list = CollectFactions(ref);
    std::string j = "[";
    bool first = true;
    for (const FacPair& fp : list) {
        std::string name = FormFullName(fp.faction);
        if (name.empty()) continue;
        if (primaryOut.empty()) primaryOut = name;
        std::string fhex = FormIdHex(FormIdOf(fp.faction));
        if (!first) j += ",";
        first = false;
        j += "{\"id\":" + JsonStr(fhex) + ",\"factionId\":" + JsonStr("0x" + fhex) + ",\"name\":" + JsonStr(name) +
             ",\"rank\":" + std::to_string(fp.rank) + ",\"rank_name\":" + JsonStr(fp.rank > 0 ? ("Rank " + std::to_string(fp.rank)) : "Member") + "}";
    }
    return j + "]";
}

float Dist(TESObjectREFR* a, TESObjectREFR* b) {
    if (!a || !b) return 1.0e10f;
    NiPoint3 pa = RefPos(a), pb = RefPos(b);
    float dx = pa.x - pb.x, dy = pa.y - pb.y, dz = pa.z - pb.z;
    if (!std::isfinite(dx) || !std::isfinite(dy) || !std::isfinite(dz)) return 1.0e10f;
    return std::sqrt(dx * dx + dy * dy + dz * dz);
}

std::string Num(double v) {
    if (!std::isfinite(v)) v = 0.0;
    char buf[32];
    std::snprintf(buf, sizeof(buf), "%.0f", v);
    return buf;
}

std::string InvJson(const std::vector<InvItem>& items, std::size_t cap) {
    std::string j = "[";
    std::size_t n = 0;
    for (const InvItem& it : items) {
        if (n >= cap) break;
        if (n++) j += ",";
        j += "{\"id\":" + JsonStr(it.id) + ",\"recordId\":" + JsonStr(it.id) + ",\"formId\":" + JsonStr("0x" + FormIdHex(it.formId)) +
             ",\"name\":" + JsonStr(it.name) + ",\"count\":" + std::to_string(it.count) + ",\"quantity\":" + std::to_string(it.count) +
             ",\"category\":" + JsonStr(it.category.empty() ? "Misc" : it.category) +
             ",\"equipped\":" + (it.equipped ? "true" : "false") + "}";
    }
    return j + "]";
}

std::string EquipJson(const std::vector<InvItem>& items) {
    std::string j = "[";
    bool first = true;
    for (const InvItem& it : items) {
        if (!it.equipped) continue;
        if (!first) j += ",";
        first = false;
        j += "{\"id\":" + JsonStr(it.id) + ",\"formId\":" + JsonStr("0x" + FormIdHex(it.formId)) + ",\"name\":" + JsonStr(it.name) +
             ",\"category\":" + JsonStr(it.category.empty() ? "Apparel" : it.category) +
             ",\"equipmentSlot\":" + JsonStr(it.slot) + "}";
    }
    return j + "]";
}

bool LooksLikeSkyrimCreature(const std::string& raceName, std::uint32_t voiceTypeId) {
    const std::uint32_t vtLocal = voiceTypeId & 0x00FFFFFFU;
    auto vit = g_voiceEdidByLocal.find(vtLocal);
    if (vit != g_voiceEdidByLocal.end()) {
        const std::string& vtEdid = vit->second;
        if (vtEdid.rfind("cr", 0) == 0) return true;
    }
    const std::string low = LowerAscii(raceName);
    if (low.empty()) return false;
    static const char* const kCreatureWords[] = {
        "wolf", "bear", "spider", "skeever", "troll", "mudcrab", "draugr", "horse", "dragon", "dog",
        "sabre cat", "hagraven", "spriggan", "atronach", "chaurus", "mammoth", "giant", "falmer",
        "riekling", "dwarven", "centurion", "sphere", "spiders", "wisp", "ice wraith", "slaughterfish",
        "deer", "elk", "fox", "goat", "cow", "chicken", "hare", "rabbit", "horker", "netch", "ash hopper",
        "gargoyle", "death hound", "lurker", "seeker", "skeleton", "werewolf", "vampire lord"
    };
    for (const char* w : kCreatureWords) {
        if (low.find(w) != std::string::npos) return true;
    }
    return false;
}

bool ActorIsPlayerTeammate(TESObjectREFR* ref) {
    if (!ref || ref == Player() || FormTypeOf(ref) != kFormType_Character) return false;
    try {
        std::uint32_t flags1 = *reinterpret_cast<const std::uint32_t*>(reinterpret_cast<const std::uint8_t*>(ref) + 0x7C);
        return (flags1 & kActorFlagIsPlayerTeammate) != 0;
    } catch (...) {
        return false;
    }
}

void* FindOpenMenuMovieView(const char* targetName, const std::uint8_t** menuOut = nullptr) {
    try {
        auto* mm = *reinterpret_cast<std::uint8_t**>(addr::kMenuManagerPtr);
        auto* sh = *reinterpret_cast<std::uint8_t**>(addr::kUIStringHolderPtr);
        if (!mm || !sh) return nullptr;
        const char* hudStr = *reinterpret_cast<const char* const*>(sh + 0x50);
        if (!hudStr || !targetName || _stricmp(hudStr, targetName) != 0) return nullptr;

        const std::uint8_t* table = mm + 0xA4;
        const std::uint32_t bucketCount = *reinterpret_cast<const std::uint32_t*>(table + 0x04);
        const std::uint32_t entriesAddress = *reinterpret_cast<const std::uint32_t*>(table + 0x18);
        if (!entriesAddress || bucketCount == 0 || bucketCount > 1024) return nullptr;

        const std::uint8_t* entries = reinterpret_cast<const std::uint8_t*>(static_cast<std::uintptr_t>(entriesAddress));
        for (std::uint32_t i = 0; i < bucketCount; ++i) {
            const std::uint8_t* entry = entries + (i * 0x10);
            const std::uint32_t next = *reinterpret_cast<const std::uint32_t*>(entry + 0x0C);
            if (!next) continue;
            const char* name = *reinterpret_cast<const char* const*>(entry + 0x00);
            if (name != hudStr && (!name || _stricmp(name, targetName) != 0)) continue;
            auto* menu = reinterpret_cast<const std::uint8_t*>(static_cast<std::uintptr_t>(
                *reinterpret_cast<const std::uint32_t*>(entry + 0x04)));
            if (!menu) return nullptr;
            if (menuOut) *menuOut = menu;
            return *reinterpret_cast<void* const*>(menu + 0x08);
        }
    } catch (...) {
    }
    return nullptr;
}

std::string ReadVitalObjJson(TESObjectREFR* p, std::uint32_t avCode) {
    double cur = 0.0, base = 0.0;
    const bool haveCur = EvalAVCurrent(p, avCode, cur);
    const bool haveBase = EvalAVBase(p, avCode, base);
    if (!haveCur) return "";
    if (haveBase && base > 0.0) {
        return "{\"current\":" + Num(cur) + ",\"base\":" + Num(base) + ",\"max\":" + Num((std::max)(cur, base)) + "}";
    }
    return "{\"current\":" + Num(cur) + "}";
}

void ReadSkillsJson(TESObjectREFR* p, std::string& outMapJson, std::string& outListJson) {
    outMapJson = "{";
    outListJson = "[";
    if (!p) {
        outMapJson += "}";
        outListJson += "]";
        return;
    }
    EnsureActorValuesResolved();
    bool first = true;
    for (const SkillSpec& s : g_skills) {
        double cur = 0.0, base = 0.0;
        if (!EvalAVCurrent(p, s.resolvedCode, cur)) continue;
        const bool haveBase = EvalAVBase(p, s.resolvedCode, base);
        if (!first) {
            outMapJson += ",";
            outListJson += ",";
        }
        first = false;
        outMapJson += JsonStr(s.displayName) + ":" + Num(cur);
        outListJson += "{\"id\":" + JsonStr(LowerAscii(s.avName)) + ",\"av\":" + JsonStr(s.avName) +
                       ",\"name\":" + JsonStr(s.displayName) + ",\"group\":" + JsonStr(s.group) +
                       ",\"current\":" + Num(cur) + ",\"base\":" + Num(haveBase ? base : cur) + "}";
    }
    outMapJson += "}";
    outListJson += "]";
}

std::string ReadPerksJson(TESObjectREFR* p) {
    if (!p || !g_okHasPerk || g_perkDefs.empty()) return "[]";
    std::string j = "[";
    bool first = true;
    std::set<std::string> seenNames;
    try {
        for (const PerkEntryDef& def : g_perkDefs) {
            const std::uint32_t fid = ResolvePluginFormId(def.plugin, def.localId);
            if (!fid) continue;
            void* perk = LookupForm(fid);
            if (!perk || FormTypeOf(perk) != kFormType_Perk) continue;
            bool has = reinterpret_cast<ActorHasPerkFn>(addr::kActorHasPerk)(p, perk);
            if (!has) continue;
            std::string disp = FormFullName(perk);
            if (disp.empty()) disp = def.name;
            if (disp.empty()) continue;
            std::string key = LowerAscii(disp) + "|" + def.skill;
            if (!seenNames.insert(key).second) continue;
            if (!first) j += ",";
            first = false;
            j += "{\"id\":" + JsonStr(def.edid.empty() ? FormIdHex(fid) : def.edid) +
                 ",\"formId\":" + JsonStr("0x" + FormIdHex(fid)) +
                 ",\"name\":" + JsonStr(disp) +
                 ",\"skill\":" + JsonStr(def.skill) + "}";
        }
    } catch (...) {
    }
    return j + "]";
}

std::string ReadShoutsJson() {
    if (!g_okPlayerKnows || g_shoutDefs.empty()) return "[]";
    std::string j = "[";
    bool first = true;
    try {
        for (const ShoutEntryDef& def : g_shoutDefs) {
            const std::uint32_t fid = ResolvePluginFormId(def.plugin, def.localId);
            if (!fid) continue;
            auto* shout = static_cast<std::uint8_t*>(LookupForm(fid));
            if (!shout || FormTypeOf(shout) != kFormType_Shout) continue;
            int unlocked = 0;
            std::string wordsArr = "[";
            bool wFirst = true;
            // TESShout::words[3] at +0x38, each entry 0x0C bytes: TESWordOfPower* word (+0), SpellItem* (+4), float recovery (+8)
            for (int w = 0; w < 3; ++w) {
                void* woop = *reinterpret_cast<void* const*>(shout + 0x38 + w * 0x0C);
                if (!woop || FormTypeOf(woop) != kFormType_WordOfPower) continue;
                bool knows = reinterpret_cast<PapyrusFormBoolFn>(addr::kPapyrusFormPlayerKnows)(nullptr, 0, woop);
                if (!knows) continue;
                ++unlocked;
                std::string trans = FormFullName(woop);
                const char* dragonWordPtr = *reinterpret_cast<const char* const*>(static_cast<const std::uint8_t*>(woop) + 0x1C);
                std::string dragonWord = SafeStr(dragonWordPtr);
                if (!wFirst) wordsArr += ",";
                wFirst = false;
                wordsArr += "{\"word\":" + JsonStr(dragonWord.empty() ? trans : dragonWord) +
                            ",\"meaning\":" + JsonStr(trans) + "}";
            }
            wordsArr += "]";
            if (unlocked <= 0) continue;
            std::string sname = FormFullName(shout);
            if (sname.empty()) sname = def.name;
            if (!first) j += ",";
            first = false;
            j += "{\"id\":" + JsonStr(def.edid.empty() ? FormIdHex(fid) : def.edid) +
                 ",\"name\":" + JsonStr(sname) +
                 ",\"words_unlocked\":" + std::to_string(unlocked) +
                 ",\"words\":" + wordsArr + "}";
        }
    } catch (...) {
    }
    return j + "]";
}

void ReadActiveEffectsJson(TESObjectREFR* p, std::string& outEffectsJson, std::string& outStandingStone) {
    outEffectsJson = "[]";
    outStandingStone.clear();
    if (!p) return;
    try {
        // Actor::magicTarget at +0x54; MagicTarget::GetActiveEffects() is virtual slot 7 (+0x1C)
        auto* mt = reinterpret_cast<std::uint8_t*>(p) + 0x54;
        void** vtbl = *reinterpret_cast<void***>(mt);
        if (!vtbl || !vtbl[7]) return;
        using GetEffectsFn = const TListNodeLE* (__thiscall*)(void*);
        const TListNodeLE* node = reinterpret_cast<GetEffectsFn>(vtbl[7])(mt);
        std::string j = "[";
        bool first = true;
        std::set<std::string> seen;
        int n = 0;
        for (; node && n < 96; node = node->next, ++n) {
            const auto* eff = static_cast<const std::uint8_t*>(node->data);
            if (!eff) continue;
            const std::uint32_t flags = *reinterpret_cast<const std::uint32_t*>(eff + 0x54);
            if (flags & 0x8000U) continue;  // ActiveEffect::kFlag_Inactive
            void* spellItem = *reinterpret_cast<void* const*>(eff + 0x30);
            const auto* effItem = *reinterpret_cast<const std::uint8_t* const*>(eff + 0x34);
            void* mgef = effItem ? *reinterpret_cast<void* const*>(effItem + 0x08) : nullptr;
            std::string sourceName = FormFullName(spellItem);
            std::string effectName = FormFullName(mgef);
            if (sourceName.empty() && effectName.empty()) continue;
            const std::string primary = !sourceName.empty() ? sourceName : effectName;
            const std::string lowSrc = LowerAscii(primary);
            if (outStandingStone.empty() && lowSrc.find("the ") == 0 && lowSrc.find(" stone") != std::string::npos) {
                outStandingStone = primary;
            }
            if (!seen.insert(lowSrc + "|" + LowerAscii(effectName)).second) continue;
            const float mag = *reinterpret_cast<const float*>(eff + 0x50);
            const float dur = *reinterpret_cast<const float*>(eff + 0x4C);
            const float elap = *reinterpret_cast<const float*>(eff + 0x48);
            const float rem = (dur > 0.0f && dur > elap) ? (dur - elap) : 0.0f;
            if (!first) j += ",";
            first = false;
            j += "{\"name\":" + JsonStr(primary) + ",\"effect\":" + JsonStr(effectName) +
                 ",\"magnitude\":" + Num(std::isfinite(mag) ? mag : 0.0) +
                 ",\"remaining\":" + Num(std::isfinite(rem) ? rem : 0.0) + "}";
            if (seen.size() >= 32) break;
        }
        outEffectsJson = j + "]";
    } catch (...) {
        outEffectsJson = "[]";
    }
}

void ReadHoldBountiesJson(int& outTotalBounty, std::string& outHoldsJson) {
    outTotalBounty = 0;
    outHoldsJson = "[]";
    if (!g_okCrimeGold || g_holdDefs.empty()) return;
    std::string j = "[";
    bool first = true;
    try {
        for (const HoldCrimeDef& h : g_holdDefs) {
            const std::uint32_t fid = ResolvePluginFormId(h.plugin, h.localId);
            if (!fid) continue;
            void* fac = LookupForm(fid);
            if (!fac || FormTypeOf(fac) != kFormType_Faction) continue;
            int gold = reinterpret_cast<PapyrusFactionIntFn>(addr::kPapyrusFactionGetCrimeGold)(nullptr, 0, fac);
            if (gold < 0) gold = 0;
            outTotalBounty += gold;
            if (!first) j += ",";
            first = false;
            j += "{\"hold\":" + JsonStr(h.hold) + ",\"capital\":" + JsonStr(h.capital) +
                 ",\"bounty\":" + std::to_string(gold) + ",\"banner\":" + JsonStr(h.banner) + "}";
        }
    } catch (...) {
    }
    outHoldsJson = j + "]";
}

struct ActiveQuestInfo {
    const void* questPtr = nullptr;
    std::uint32_t formId = 0;
    std::string title;
    int stage = 0;
    bool journalActive = false;
    std::vector<std::string> objectives;
};

std::vector<ActiveQuestInfo> CollectRunningQuests(std::size_t maxCount) {
    std::vector<ActiveQuestInfo> out;
    try {
        const auto* dh = *reinterpret_cast<const std::uint8_t* const*>(addr::kDataHandlerPtr);
        if (!dh) return out;
        // DataHandler::quests tArray<TESQuest*> is at offset 0x3D8? Wait: compute from DataHandler::factions / LookupForm or scan quests tArray safely!
        // Wait: DataHandler layout in SKSE 1.07.03 GameData.h:
        // unk000(4) + unk004(4) + 73 arrays * 12 bytes before quests! Let's check exact offset or check FormTypeOf(q) == kFormType_Quest!
        // Even safer & zero-offset-risk: locate the tArray<TESQuest*> in DataHandler whose entries have FormTypeOf == kFormType_Quest, OR resolve directly!
        const std::uint8_t* questsArr = nullptr;
        for (std::size_t off = 0x300; off + 12 <= 0x520; off += 4) {
            auto* const* entries = *reinterpret_cast<void* const* const*>(dh + off);
            const std::uint32_t cap = *reinterpret_cast<const std::uint32_t*>(dh + off + 4);
            const std::uint32_t cnt = *reinterpret_cast<const std::uint32_t*>(dh + off + 8);
            if (!entries || cnt < 100 || cnt > 16384 || cap < cnt || cap > 32768) continue;
            void* q0 = entries[0];
            void* q1 = entries[cnt / 2];
            if (q0 && q1 && FormTypeOf(q0) == kFormType_Quest && FormTypeOf(q1) == kFormType_Quest) {
                questsArr = dh + off;
                break;
            }
        }
        if (!questsArr) return out;
        auto* const* entries = *reinterpret_cast<void* const* const*>(questsArr);
        const std::uint32_t count = *reinterpret_cast<const std::uint32_t*>(questsArr + 8);
        for (std::uint32_t i = 0; entries && i < count && i < 8192; ++i) {
            void* q = entries[i];
            if (!q || FormTypeOf(q) != kFormType_Quest) continue;
            const auto* qb = static_cast<const std::uint8_t*>(q);
            const std::uint16_t qflags = *reinterpret_cast<const std::uint16_t*>(qb + 0x80);
            if ((qflags & 1U) == 0 || (qflags & 2U) != 0) continue;  // must be running & not completed
            if (g_okQuestCompleted && reinterpret_cast<PapyrusQuestBoolFn>(addr::kPapyrusQuestIsCompleted)(nullptr, 0, q))
                continue;
            const std::uint32_t fid = FormIdOf(q);
            if ((fid & 0x00FFFFFFU) == 0x000801U) continue;  // skip internal SentQ
            std::string title = FormFullName(q);
            if (title.empty()) continue;  // unnamed dialogue/controller quests are not journal quests
            int stage = g_okQuestStage ? reinterpret_cast<PapyrusQuestIntFn>(addr::kPapyrusQuestGetStageId)(nullptr, 0, q) : 0;
            if (stage <= 0) continue;
            bool tracked = g_okQuestActive ? reinterpret_cast<PapyrusQuestBoolFn>(addr::kPapyrusQuestIsActive)(nullptr, 0, q) : false;

            ActiveQuestInfo info;
            info.questPtr = q;
            info.formId = fid;
            info.title = title;
            info.stage = stage;
            info.journalActive = tracked;

            // TESQuest::objectives tList<Objective> at +0x90 (SKSE GameForms.h:1575)
            const auto* objNode = reinterpret_cast<const TListNodeLE*>(qb + 0x90);
            for (int k = 0; objNode && k < 16; objNode = objNode->next, ++k) {
                const auto* obj = static_cast<const std::uint8_t*>(objNode->data);
                if (!obj) continue;
                // Objective::unk14 holds state flags (bit 0 = displayed, bit 1 = completed)
                const std::uint32_t state = *reinterpret_cast<const std::uint32_t*>(obj + 0x14);
                if ((state & 1U) == 0 || (state & 2U) != 0) continue;
                const char* txt = *reinterpret_cast<const char* const*>(obj + 0x00);
                std::string otext = SafeStr(txt);
                if (!otext.empty()) info.objectives.push_back(otext);
            }
            out.push_back(std::move(info));
            if (out.size() >= maxCount) break;
        }
    } catch (...) {
    }
    return out;
}

std::string ActiveQuestsJson() {
    auto quests = CollectRunningQuests(48);
    std::sort(quests.begin(), quests.end(), [](const ActiveQuestInfo& a, const ActiveQuestInfo& b) {
        if (a.journalActive != b.journalActive) return a.journalActive > b.journalActive;
        return a.title < b.title;
    });
    std::string j = "[";
    for (std::size_t i = 0; i < quests.size(); ++i) {
        if (i) j += ",";
        const ActiveQuestInfo& q = quests[i];
        std::string objs = "[";
        for (std::size_t k = 0; k < q.objectives.size(); ++k) {
            if (k) objs += ",";
            objs += JsonStr(q.objectives[k]);
        }
        objs += "]";
        j += "{\"id\":" + JsonStr(FormIdHex(q.formId)) + ",\"name\":" + JsonStr(q.title) +
             ",\"title\":" + JsonStr(q.title) + ",\"stage\":" + std::to_string(q.stage) +
             ",\"tracked\":" + (q.journalActive ? "true" : "false") +
             ",\"objectives\":" + objs + "}";
    }
    return j + "]";
}

std::string CompanionsJson() {
    auto nearList = NearbyActors(6000.0f, 64);
    std::string j = "[";
    bool first = true;
    for (const ActorInfo& a : nearList) {
        if (a.dead || !a.teammate) continue;
        if (!first) j += ",";
        first = false;
        j += "{\"id\":" + JsonStr(FormIdHex(a.baseId)) + ",\"refId\":" + JsonStr(FormIdHex(a.refId)) +
             ",\"name\":" + JsonStr(a.name) + ",\"race\":" + JsonStr(a.race) +
             ",\"level\":" + std::to_string(a.level) + ",\"distance\":" + Num(a.distance) + "}";
    }
    return j + "]";
}

std::string BodiesNearJson() {
    auto nearList = NearbyActors(1200.0f, 32);
    std::string j = "[";
    bool first = true;
    for (const ActorInfo& a : nearList) {
        if (!a.dead) continue;
        if (!first) j += ",";
        first = false;
        j += "{\"id\":" + JsonStr(FormIdHex(a.baseId)) + ",\"refId\":" + JsonStr(FormIdHex(a.refId)) +
             ",\"name\":" + JsonStr(a.name) + ",\"race\":" + JsonStr(a.race) +
             ",\"distance\":" + Num(a.distance) + "}";
    }
    return j + "]";
}

}  // namespace

bool EngineVerifyAddresses() {
    static const std::uint8_t kLookupPrologue[8] = {0x51, 0x56, 0x57, 0xB9, 0xE4, 0x59, 0x2E, 0x01};
    static const std::uint8_t kHandlePrologue[8] = {0x53, 0x55, 0x8B, 0x6C, 0x24, 0x0C, 0x8B, 0x45};
    static const std::uint8_t kSayPrologue[8] = {0x83, 0xEC, 0x10, 0x53, 0x57, 0x8B, 0x7C, 0x24};

    static const std::uint8_t kLookupAVPrologue[8] = {0x53, 0x8B, 0x5C, 0x24, 0x08, 0x56, 0x57, 0xBF};
    static const std::uint8_t kGetAVPrologue[8] = {0x8B, 0x44, 0x24, 0x04, 0x83, 0xEC, 0x08, 0x56};
    static const std::uint8_t kHasPerkPrologue[8] = {0x8B, 0xC1, 0x8B, 0x88, 0x88, 0x00, 0x00, 0x00};
    static const std::uint8_t kCrimeGoldPrologue[8] = {0x8B, 0x0D, 0xE4, 0xE8, 0xB2, 0x01, 0x8B, 0x01};
    static const std::uint8_t kPlayerKnowsPrologue[8] = {0x8B, 0x4C, 0x24, 0x0C, 0x8B, 0x01, 0x8B, 0x50};
    static const std::uint8_t kGetScenePrologue[8] = {0x8B, 0x4C, 0x24, 0x0C, 0x8B, 0x01, 0x8B, 0x90};
    static const std::uint8_t kQuestStagePrologue[8] = {0x8B, 0x4C, 0x24, 0x0C, 0xE9, 0x87, 0x62, 0xC5};
    static const std::uint8_t kQuestActivePrologue[8] = {0x8B, 0x4C, 0x24, 0x0C, 0xE9, 0x37, 0x62, 0xC5};
    static const std::uint8_t kQuestDonePrologue[8] = {0x8B, 0x44, 0x24, 0x0C, 0x0F, 0xB7, 0x80, 0x80};

    bool ok1 = BytesMatch(addr::kLookupFormByID, kLookupPrologue, 8);
    bool ok2 = BytesMatch(addr::kLookupREFRByHandle, kHandlePrologue, 8);
    bool ok3 = BytesMatch(addr::kPapyrusSay, kSayPrologue, 8);

    g_okLookupAV = BytesMatch(addr::kLookupActorValueByName, kLookupAVPrologue, 8);
    g_okGetAV = BytesMatch(addr::kCmdGetActorValueEval, kGetAVPrologue, 8);
    g_okGetBaseAV = BytesMatch(addr::kCmdGetBaseActorValueEval, kGetAVPrologue, 8);
    g_okHasPerk = BytesMatch(addr::kActorHasPerk, kHasPerkPrologue, 8);
    g_okCrimeGold = BytesMatch(addr::kPapyrusFactionGetCrimeGold, kCrimeGoldPrologue, 8);
    g_okPlayerKnows = BytesMatch(addr::kPapyrusFormPlayerKnows, kPlayerKnowsPrologue, 8);
    g_okGetCurrentScene = BytesMatch(addr::kPapyrusGetCurrentScene, kGetScenePrologue, 8);
    g_okQuestStage = BytesMatch(addr::kPapyrusQuestGetStageId, kQuestStagePrologue, 8);
    g_okQuestActive = BytesMatch(addr::kPapyrusQuestIsActive, kQuestActivePrologue, 8);
    g_okQuestCompleted = BytesMatch(addr::kPapyrusQuestIsCompleted, kQuestDonePrologue, 8);

    Log("Verify LE 1.9.32: LookupFormByID=%d LookupREFRByHandle=%d PapyrusSay=%d av=%d/%d/%d perk=%d crime=%d shout=%d scene=%d quest=%d/%d/%d",
        ok1 ? 1 : 0, ok2 ? 1 : 0, ok3 ? 1 : 0,
        g_okLookupAV ? 1 : 0, g_okGetAV ? 1 : 0, g_okGetBaseAV ? 1 : 0,
        g_okHasPerk ? 1 : 0, g_okCrimeGold ? 1 : 0, g_okPlayerKnows ? 1 : 0,
        g_okGetCurrentScene ? 1 : 0, g_okQuestStage ? 1 : 0, g_okQuestActive ? 1 : 0, g_okQuestCompleted ? 1 : 0);
    return ok1 && ok2 && ok3;
}

void GameStateInit() {
    if (g_tablesLoaded) return;
    g_tablesLoaded = true;

    const std::string dataDir = GameRoot() + "sentient_data\\";

    std::ifstream items(dataDir + "esm_item_ids.json");
    if (items) {
        std::stringstream ss;
        ss << items.rdbuf();
        JsonValue v;
        if (ParseJson(ss.str(), v)) {
            for (const auto& kv : v.fields) {
                std::string edid = kv.second.Str();
                std::string hex = kv.first;
                for (char& c : hex) c = static_cast<char>(toupper(static_cast<unsigned char>(c)));
                if (!edid.empty() && !hex.empty()) {
                    g_itemFormByEdid[LowerAscii(edid)] = LowerAscii(hex);
                    g_itemEdidByHex[hex] = edid;
                }
            }
        }
    }

    std::ifstream voices(dataDir + "esm_voice_types.json");
    if (voices) {
        std::stringstream ss;
        ss << voices.rdbuf();
        JsonValue v;
        if (ParseJson(ss.str(), v)) {
            for (const auto& kv : v.fields) {
                std::uint32_t fid = static_cast<std::uint32_t>(std::strtoul(kv.first.c_str(), nullptr, 16));
                std::string edid = LowerAscii(kv.second.Str());
                if (fid && !edid.empty()) g_voiceEdidByLocal[fid & 0x00FFFFFFU] = edid;
            }
        }
    }

    std::ifstream perks(dataDir + "esm_perks.json");
    if (perks) {
        std::stringstream ss;
        ss << perks.rdbuf();
        JsonValue v;
        if (ParseJson(ss.str(), v)) {
            for (const JsonValue& row : v["perks"].items) {
                std::string fidStr = row["form_id"].Str();
                std::uint32_t fid = static_cast<std::uint32_t>(std::strtoul(fidStr.c_str(), nullptr, 16));
                if (!fid) continue;
                g_perkDefs.push_back({
                    row["plugin"].Str("Skyrim.esm"),
                    fid & 0x00FFFFFFU,
                    row["editor_id"].Str(),
                    row["name"].Str(),
                    row["skill"].Str("Special"),
                });
            }
        }
    }

    std::ifstream shouts(dataDir + "esm_shouts.json");
    if (shouts) {
        std::stringstream ss;
        ss << shouts.rdbuf();
        JsonValue v;
        if (ParseJson(ss.str(), v)) {
            for (const JsonValue& row : v["shouts"].items) {
                std::string fidStr = row["form_id"].Str();
                std::uint32_t fid = static_cast<std::uint32_t>(std::strtoul(fidStr.c_str(), nullptr, 16));
                if (!fid) continue;
                g_shoutDefs.push_back({
                    row["plugin"].Str("Skyrim.esm"),
                    fid & 0x00FFFFFFU,
                    row["editor_id"].Str(),
                    row["name"].Str(),
                });
            }
        }
    }

    std::ifstream holds(dataDir + "esm_crime_factions.json");
    if (holds) {
        std::stringstream ss;
        ss << holds.rdbuf();
        JsonValue v;
        if (ParseJson(ss.str(), v)) {
            for (const JsonValue& row : v["holds"].items) {
                std::uint32_t lid = static_cast<std::uint32_t>(std::strtoul(row["local_id"].Str().c_str(), nullptr, 16));
                if (!lid) continue;
                g_holdDefs.push_back({
                    row["plugin"].Str("Skyrim.esm"),
                    lid & 0x00FFFFFFU,
                    row["hold"].Str(),
                    row["capital"].Str(),
                    row["banner"].Str(),
                });
            }
        }
    }

    Log("Skyrim LE telemetry tables loaded: items=%u voices=%u perks=%u shouts=%u holds=%u",
        static_cast<unsigned>(g_itemEdidByHex.size()),
        static_cast<unsigned>(g_voiceEdidByLocal.size()),
        static_cast<unsigned>(g_perkDefs.size()),
        static_cast<unsigned>(g_shoutDefs.size()),
        static_cast<unsigned>(g_holdDefs.size()));
}

std::string LookupItemFormId(const std::string& idOrHex) {
    std::string low = LowerAscii(idOrHex);
    if (low == "gold001" || low == "gold_001" || low == "caps001" || low == "septims" || low == "gold") return "0000000f";
    if (low.rfind("0x", 0) == 0) low = low.substr(2);
    bool hex = !low.empty() && low.size() <= 8 && low.find_first_not_of("0123456789abcdef") == std::string::npos;
    if (hex) return low;
    auto it = g_itemFormByEdid.find(low);
    return it == g_itemFormByEdid.end() ? "" : it->second;
}

std::string LookupItemEditorId(std::uint32_t formId) {
    std::string hex = FormIdHex(formId);
    auto it = g_itemEdidByHex.find(hex);
    if (it != g_itemEdidByHex.end() && !it->second.empty()) return it->second;
    std::string local = FormIdHex(formId & 0x00FFFFFFU);
    auto it2 = g_itemEdidByHex.find(local);
    return (it2 != g_itemEdidByHex.end() && !it2->second.empty()) ? it2->second : hex;
}

std::string FormIdHex(std::uint32_t id) {
    char buf[16];
    std::snprintf(buf, sizeof(buf), "%08X", id);
    return buf;
}

TESObjectREFR* Player() {
    try {
        auto* p = *reinterpret_cast<TESObjectREFR**>(addr::kThePlayerPtr);
        if (p) return p;
        return static_cast<TESObjectREFR*>(LookupForm(0x14));
    } catch (...) {
        return nullptr;
    }
}

NiPoint3 PlayerPosition() { return RefPos(Player()); }

namespace {
void RunSayProbe();
}

void SanitizePlayerTransform() {
    RunSayProbe();
    TESObjectREFR* p = Player();
    if (!p) return;
    NiPoint3 pos = RefPos(p);
    auto ok = [](float v, float lim) { return std::isfinite(v) && std::fabs(v) <= lim; };
    if (ok(pos.x, 500000.0f) && ok(pos.y, 500000.0f) && ok(pos.z, 200000.0f)) {
        g_lastGoodPlayerPos = pos;
        g_haveLastGoodPlayerPos = true;
    } else if (g_haveLastGoodPlayerPos) {
        try {
            *reinterpret_cast<NiPoint3*>(reinterpret_cast<std::uint8_t*>(p) + 0x34) = g_lastGoodPlayerPos;
        } catch (...) {
        }
    }
}

TESObjectREFR* CrosshairRef() {
    try {
        auto holder = *reinterpret_cast<std::uintptr_t*>(addr::kCrosshairHolderPtr);
        if (!holder) return nullptr;
        std::uint32_t handle = *reinterpret_cast<const std::uint32_t*>(holder + 0x04);
        TESObjectREFR* ref = LookupRefHandle(handle);
        if (ref) ReleaseRefFromHandle(ref);
        return ref;
    } catch (...) {
        return nullptr;
    }
}

bool IsMenuOpenKind(MenuKind kind) {
    try {
        auto* mm = *reinterpret_cast<void**>(addr::kMenuManagerPtr);
        auto* sh = *reinterpret_cast<std::uint8_t**>(addr::kUIStringHolderPtr);
        if (!mm || !sh) return false;
        std::size_t off = 0;
        switch (kind) {
            case MenuKind::Loading: off = 0x74; break;
            case MenuKind::Main: off = 0x54; break;
            case MenuKind::Barter: off = 0x7C; break;
            case MenuKind::Book: off = 0xA8; break;
            case MenuKind::Container: off = 0x98; break;
            case MenuKind::Console: off = 0x48; break;
            case MenuKind::Dialogue: off = 0x4C; break;
        }
        return reinterpret_cast<IsMenuOpenFn>(addr::kMenuManagerIsMenuOpen)(mm, sh + off);
    } catch (...) {
        return false;
    }
}

bool IsMenuMode() {
    try {
        auto* mm = *reinterpret_cast<const std::uint8_t**>(addr::kMenuManagerPtr);
        if (!mm) return true;
        if (*reinterpret_cast<const std::uint32_t*>(mm + 0xC0) > 0) return true;
        return IsMenuOpenKind(MenuKind::Dialogue) || IsMenuOpenKind(MenuKind::Barter) ||
               IsMenuOpenKind(MenuKind::Container) || IsMenuOpenKind(MenuKind::Book) ||
               IsMenuOpenKind(MenuKind::Console);
    } catch (...) {
        return true;
    }
}

bool IsGameMode() {
    return Player() != nullptr && PlayerCellPtr() != nullptr &&
           !IsMenuOpenKind(MenuKind::Main) && !IsMenuOpenKind(MenuKind::Loading);
}

bool IsLivingActor(TESObjectREFR* ref) {
    if (!ref || ref == Player()) return false;
    try {
        if (FormTypeOf(ref) != kFormType_Character) return false;
        return !reinterpret_cast<PapyrusActorBoolFn>(addr::kPapyrusActorIsDead)(nullptr, 0, ref);
    } catch (...) {
        return false;
    }
}

bool Describe(TESObjectREFR* ref, ActorInfo& out) {
    out = ActorInfo{};
    if (!ref) return false;
    try {
        void* base = RefBase(ref);
        if (!base) return false;
        out.ref = ref;
        out.refId = FormIdOf(ref);
        out.baseId = FormIdOf(base);
        // Leveled actors (guards, bandits, soldiers) get a temporary FFxxxxxx base form that is rebuilt on
        // every load, so the same guard would get a new generated name and lose its memories each session.
        // Key them by their placed reference instead, which stays the same across loads.
        if ((out.baseId >> 24) == 0xFFu && out.refId) out.baseId = out.refId;
        const char* rname = reinterpret_cast<ThisStrFn>(addr::kRefGetReferenceName)(ref);
        out.name = SafeStr(rname);
        if (out.name.empty()) out.name = FormFullName(base);

        if (FormTypeOf(base) == kFormType_NPC) {
            const auto* nb = static_cast<const std::uint8_t*>(base);
            std::uint32_t flags = *reinterpret_cast<const std::uint32_t*>(nb + 0x24);
            out.female = (flags & 1U) != 0;
            void* vt = *reinterpret_cast<void* const*>(nb + 0x40);
            out.voiceTypeId = vt ? FormIdOf(vt) : 0;
            void* race = *reinterpret_cast<void* const*>(nb + 0xC4);
            out.race = FormFullName(race);
            out.creature = LooksLikeSkyrimCreature(out.race, out.voiceTypeId);
            void* cls = *reinterpret_cast<void* const*>(nb + 0x10C);
            out.className = FormFullName(cls);
        }
        if (out.name.empty()) out.name = out.creature ? "Creature" : "Citizen";
        out.health = EvalHealth(ref);
        out.dead = reinterpret_cast<PapyrusActorBoolFn>(addr::kPapyrusActorIsDead)(nullptr, 0, ref);
        out.teammate = ActorIsPlayerTeammate(ref);
        out.level = (std::max)(1, reinterpret_cast<PapyrusActorIntFn>(addr::kPapyrusActorGetLevel)(nullptr, 0, ref));
        out.distance = Dist(ref, Player());
        TESObjectREFR* pl = Player();
        if (pl && ref != pl) {
            int rank = reinterpret_cast<PapyrusRelRankFn>(addr::kPapyrusGetRelRank)(nullptr, 0, ref, pl);
            out.disposition = 50.0 + rank * 15.0;
        }
        ReadFactionsJson(ref, ref == pl, out.primaryFaction);
        return true;
    } catch (...) {
        return false;
    }
}

std::vector<ActorInfo> NearbyActors(float radius, std::size_t limit) {
    std::vector<ActorInfo> out;
    TESObjectREFR* player = Player();
    if (!player) return out;
    std::uint32_t i = 0, count = 0, resolved = 0, characters = 0, describeFailed = 0;
    float nearest = 1.0e10f;
    try {
        auto* proc = *reinterpret_cast<const std::uint8_t* const*>(addr::kProcessListsPtr);
        if (!proc) return out;
        auto* handles = *reinterpret_cast<const std::uint32_t* const*>(proc + 0x28);
        count = *reinterpret_cast<const std::uint32_t*>(proc + 0x30);
        for (i = 0; handles && i < count && i < 256; ++i) {
            TESObjectREFR* ref = LookupRefHandle(handles[i]);
            if (!ref) continue;
            ++resolved;
            if (ref != player && FormTypeOf(ref) == kFormType_Character) {
                ++characters;
                float d = Dist(ref, player);
                if (std::isfinite(d) && d < nearest) nearest = d;
                if (std::isfinite(d) && d <= radius) {
                    ActorInfo info;
                    if (Describe(ref, info)) out.push_back(std::move(info));
                    else ++describeFailed;
                }
            }
            ReleaseRefFromHandle(ref);
        }
        if (out.empty() && radius >= 600.0f) {
            static std::uint64_t s_lastEmptyLog = 0;
            const std::uint64_t now = NowMs();
            if (now - s_lastEmptyLog >= 10000) {
                s_lastEmptyLog = now;
                Log("NearbyActors empty: radius=%.0f highHandles=%u resolved=%u characters=%u nearest=%.0f describeFailed=%u",
                    radius, count, resolved, characters, nearest, describeFailed);
            }
        }
    } catch (...) {
        static std::uint64_t s_lastFaultLog = 0;
        const std::uint64_t now = NowMs();
        if (now - s_lastFaultLog >= 5000) {
            s_lastFaultLog = now;
            Log("NearbyActors faulted at process handle %u of %u (%u actors kept)", i, count,
                static_cast<unsigned>(out.size()));
        }
    }
    std::sort(out.begin(), out.end(), [](const ActorInfo& a, const ActorInfo& b) { return a.distance < b.distance; });
    if (out.size() > limit) out.resize(limit);
    return out;
}

std::vector<InvItem> ActorItems(TESObjectREFR* ref) {
    std::vector<InvItem> out;
    if (!ref) return out;
    std::map<void*, int> baseCounts;
    std::set<void*> seen;
    try {
        void* base = RefBase(ref);
        if (base && FormTypeOf(base) == kFormType_NPC) {
            const auto* nb = static_cast<const std::uint8_t*>(base);
            auto* entries = *reinterpret_cast<std::uint8_t* const* const*>(nb + 0x5C);
            std::uint32_t num = *reinterpret_cast<const std::uint32_t*>(nb + 0x60);
            for (std::uint32_t i = 0; entries && i < num && i < 256; ++i) {
                const std::uint8_t* e = entries[i];
                if (!e) continue;
                std::int32_t cnt = *reinterpret_cast<const std::int32_t*>(e + 0x00);
                void* item = *reinterpret_cast<void* const*>(e + 0x04);
                if (item && cnt > 0 && IsCarryable(FormTypeOf(item))) baseCounts[item] += cnt;
            }
        }
        auto append = [&](void* form, int count, bool equipped) {
            const std::uint8_t ft = form ? FormTypeOf(form) : 0;
            if (!form || count <= 0 || !IsCarryable(ft)) return;
            std::uint32_t fid = FormIdOf(form);
            std::string name = FormFullName(form);
            if (name.empty() && (fid & 0x00FFFFFFU) == 0x0000000FU) name = "Gold";
            if (name.empty()) return;
            InvItem it;
            it.formId = fid;
            it.id = LookupItemEditorId(fid);
            it.name = name;
            it.count = count;
            it.equipped = equipped;
            it.category = ItemCategoryForFormType(ft, fid);
            if (equipped) it.slot = (ft == kFormType_Weapon) ? "weapon" : ((ft == kFormType_Ammo) ? "ammo" : "apparel");
            out.push_back(std::move(it));
        };
        if (BSExtraDataLE* ex = FindExtra(reinterpret_cast<const std::uint8_t*>(ref) + 0x48, 0x15)) {
            auto* data = *reinterpret_cast<const std::uint8_t* const*>(reinterpret_cast<const std::uint8_t*>(ex) + 0x0C);
            auto* objList = data ? *reinterpret_cast<const TListNodeLE* const*>(data) : nullptr;
            int n = 0;
            for (const TListNodeLE* node = objList; node && n < 512; node = node->next, ++n) {
                const auto* entry = static_cast<const std::uint8_t*>(node->data);
                if (!entry) continue;
                void* item = *reinterpret_cast<void* const*>(entry + 0x00);
                const auto* extList = *reinterpret_cast<const TListNodeLE* const*>(entry + 0x04);
                std::int32_t delta = *reinterpret_cast<const std::int32_t*>(entry + 0x08);
                if (!item) continue;
                seen.insert(item);
                int bcnt = 0;
                if (auto bi = baseCounts.find(item); bi != baseCounts.end()) bcnt = bi->second;
                bool worn = false;
                int k = 0;
                for (const TListNodeLE* en = extList; en && k < 32; en = en->next, ++k) {
                    if (en->data && ExtraHasWorn(en->data)) {
                        worn = true;
                        break;
                    }
                }
                append(item, bcnt + delta, worn);
            }
        }
        for (const auto& kv : baseCounts) {
            if (seen.find(kv.first) == seen.end()) append(kv.first, kv.second, false);
        }
    } catch (...) {
    }
    return out;
}

float ActorDistance(TESObjectREFR* a, TESObjectREFR* b) { return Dist(a, b); }
NiPoint3 ActorPosition(TESObjectREFR* ref) { return RefPos(ref); }

float ActorHeading(TESObjectREFR* ref) {
    // Same TESObjectREFR rotation used by PoseActorsJson, in radians.
    return *reinterpret_cast<const float*>(reinterpret_cast<const std::uint8_t*>(ref) + 0x30);
}

TESObjectREFR* NearestActor(float radius) {
    auto list = NearbyActors(radius, 32);
    for (const ActorInfo& a : list) {
        if (!a.dead) return a.ref;
    }
    return nullptr;
}

const void* PlayerCellPtr() {
    TESObjectREFR* p = Player();
    if (!p) return nullptr;
    try {
        return *reinterpret_cast<const void* const*>(reinterpret_cast<const std::uint8_t*>(p) + 0x40);
    } catch (...) {
        return nullptr;
    }
}

namespace {
std::string PoseNum(double v, int digits) {
    if (!std::isfinite(v)) v = 0.0;
    char buf[40];
    std::snprintf(buf, sizeof(buf), "%.*f", digits, v);
    return buf;
}
}  // namespace

// Live map pose. TESObjectREFR (SKSE 1.07.03 GameReferences.h:244-247): rot +0x28 (z = heading, radians),
// pos +0x34, parentCell +0x40; the worldspace through TESObjectREFR::GetWorldspace (0x4D5EB0), as CellName() does.
std::string PlayerPoseJson() {
    TESObjectREFR* p = Player();
    if (!p) return "null";
    try {
        const NiPoint3 pos = RefPos(p);
        if (!std::isfinite(pos.x) || !std::isfinite(pos.y) || !std::isfinite(pos.z) || std::fabs(pos.x) > 500000.0f ||
            std::fabs(pos.y) > 500000.0f)
            return "null";
        const float heading = *reinterpret_cast<const float*>(reinterpret_cast<const std::uint8_t*>(p) + 0x30);
        std::string j = "{\"x\":" + PoseNum(pos.x, 1) + ",\"y\":" + PoseNum(pos.y, 1) + ",\"z\":" + PoseNum(pos.z, 1) +
                        ",\"heading\":" + PoseNum(std::isfinite(heading) ? heading : 0.0f, 4);
        void* cell = *reinterpret_cast<void* const*>(reinterpret_cast<const std::uint8_t*>(p) + 0x40);
        if (cell) {
            j += ",\"cell_id\":" + JsonStr(FormIdHex(FormIdOf(cell))) + ",\"cell_name\":" + JsonStr(FormFullName(cell));
            void* ws = reinterpret_cast<ThisFormFn>(addr::kRefGetWorldspace)(p);
            if (ws) {
                j += ",\"interior\":false,\"world_id\":" + JsonStr(FormIdHex(FormIdOf(ws))) +
                     ",\"world_name\":" + JsonStr(FormFullName(ws));
            } else {
                j += ",\"interior\":true";
            }
        }
        return j + "}";
    } catch (...) {
        return "null";
    }
}

std::string PoseActorsJson(const std::vector<ActorInfo>& actors) {
    std::string j = "[";
    bool first = true;
    for (const ActorInfo& a : actors) {
        if (!a.ref) continue;
        try {
            const NiPoint3 pos = RefPos(a.ref);
            if (!std::isfinite(pos.x) || !std::isfinite(pos.y) || !std::isfinite(pos.z)) continue;
            const float heading = *reinterpret_cast<const float*>(reinterpret_cast<const std::uint8_t*>(a.ref) + 0x30);
            if (!first) j += ",";
            first = false;
            // base/female/race/class let the daemon give generic NPCs anywhere on the map a stable generated name.
            j += "{\"id\":" + JsonStr(FormIdHex(a.refId)) + ",\"base\":" + JsonStr(FormIdHex(a.baseId)) +
                 ",\"name\":" + JsonStr(a.name) + ",\"female\":" + (a.female ? "true" : "false") +
                 ",\"race\":" + JsonStr(a.race) + ",\"class\":" + JsonStr(a.className) + ",\"x\":" + PoseNum(pos.x, 0) +
                 ",\"y\":" + PoseNum(pos.y, 0) + ",\"z\":" + PoseNum(pos.z, 0) +
                 ",\"heading\":" + PoseNum(std::isfinite(heading) ? heading : 0.0f, 3) +
                 ",\"creature\":" + (a.creature ? "true" : "false") + ",\"dead\":" + (a.dead ? "true" : "false") +
                 (a.disposition >= 0 ? ",\"disposition\":" + Num(a.disposition) : std::string()) + "}";
        } catch (...) {
        }
    }
    return j + "]";
}

std::string CellName() {
    TESObjectREFR* p = Player();
    if (!p) return "Skyrim";
    try {
        void* cell = *reinterpret_cast<void* const*>(reinterpret_cast<const std::uint8_t*>(p) + 0x40);
        std::string cname = FormFullName(cell);
        void* ws = reinterpret_cast<ThisFormFn>(addr::kRefGetWorldspace)(p);
        std::string wname = FormFullName(ws);
        if (!cname.empty() && !wname.empty() && cname != wname) return wname + ", " + cname;
        if (!cname.empty()) return cname;
        if (!wname.empty()) return wname;
    } catch (...) {
    }
    return "Skyrim";
}

std::string PlayerName() {
    TESObjectREFR* p = Player();
    if (!p) return "Prisoner";
    std::string n = SafeStr(reinterpret_cast<ThisStrFn>(addr::kRefGetReferenceName)(p));
    if (n.empty()) n = FormFullName(RefBase(p));
    return n.empty() ? "Prisoner" : n;
}

std::string ActivePlayerNoteName() { return ""; }

std::uint32_t FindFaction(TESObjectREFR* ref, const std::string& key, std::string& nameOut, int& rankOut) {
    rankOut = -1;
    std::string want = LowerAscii(key);
    if (want.rfind("0x", 0) == 0) want = want.substr(2);
    bool isHex = !want.empty() && want.size() <= 8 && want.find_first_not_of("0123456789abcdef") == std::string::npos;
    std::uint32_t wantId = isHex ? static_cast<std::uint32_t>(std::strtoul(want.c_str(), nullptr, 16)) : 0;
    for (const FacPair& fp : CollectFactions(ref)) {
        std::uint32_t fid = FormIdOf(fp.faction);
        std::string nm = FormFullName(fp.faction);
        if ((isHex && fid == wantId) || (!nm.empty() && LowerAscii(nm) == want)) {
            nameOut = nm.empty() ? FormIdHex(fid) : nm;
            rankOut = fp.rank;
            return fid;
        }
    }
    return 0;
}

std::string WeatherText() {
    try {
        void* w = reinterpret_cast<void* (__cdecl*)()>(addr::kPapyrusGetWeather)();
        if (!w || FormTypeOf(w) != kFormType_Weather) return "";
        // Also check full name / form ID modulo common Skyrim weather forms
        const std::uint32_t local = FormIdOf(w) & 0x00FFFFFFU;
        if (local == 0x000C8220U || local == 0x0010A23CU || local == 0x0004D7FBU) return "snow";
        if (local == 0x000C821FU || local == 0x0010A23BU) return "rain";
        if (local == 0x000C821EU) return "foggy";
        if (local == 0x0010E1F2U || local == 0x0000081AU) return "clear";
        std::string ed = LowerAscii(FormFullName(w));
        if (ed.find("snow") != std::string::npos || ed.find("blizzard") != std::string::npos) return "snow";
        if (ed.find("storm") != std::string::npos) return "stormy";
        if (ed.find("rain") != std::string::npos) return "rain";
        if (ed.find("fog") != std::string::npos || ed.find("mist") != std::string::npos) return "foggy";
        if (ed.find("cloud") != std::string::npos || ed.find("overcast") != std::string::npos) return "cloudy";
        if (ed.find("clear") != std::string::npos || ed.find("pleasant") != std::string::npos) return "clear";
    } catch (...) {
    }
    return "";
}

std::string PlayerDataJson() {
    EnsureActorValuesResolved();
    TESObjectREFR* p = Player();
    ActorInfo me;
    if (p) Describe(p, me);
    std::string dummy;
    std::string facs = p ? ReadFactionsJson(p, true, dummy) : "[]";
    auto items = p ? ActorItems(p) : std::vector<InvItem>{};

    int goldCount = 0;
    for (const InvItem& it : items) {
        if ((it.formId & 0x00FFFFFFU) == 0x0000000FU) goldCount += it.count;
    }

    const std::string hpJson = p ? ReadVitalObjJson(p, g_avHealth) : "";
    const std::string mpJson = p ? ReadVitalObjJson(p, g_avMagicka) : "";
    const std::string spJson = p ? ReadVitalObjJson(p, g_avStamina) : "";

    std::string skillsMap = "{}", skillsList = "[]";
    if (p) ReadSkillsJson(p, skillsMap, skillsList);

    double soulsVal = 0.0, cwMax = 0.0, cwCur = 0.0;
    const bool haveSouls = p && EvalAVCurrent(p, g_avDragonSouls, soulsVal);
    const bool haveCwMax = p && EvalAVCurrent(p, g_avCarryWeight, cwMax);
    const bool haveCwCur = p && EvalAVCurrent(p, g_avInventoryWeight, cwCur);

    int perkPoints = 0;
    if (p) {
        try {
            // SKSE 1.07.03 GameReferences.h:584 STATIC_ASSERT(offsetof(PlayerCharacter, numPerkPoints) == 0x6E1)
            perkPoints = static_cast<int>(reinterpret_cast<const std::uint8_t*>(p)[0x6E1]);
        } catch (...) {
            perkPoints = 0;
        }
    }

    int totalBounty = 0;
    std::string holdBountiesJson = "[]";
    ReadHoldBountiesJson(totalBounty, holdBountiesJson);

    std::string effectsJson = "[]", standingStone;
    if (p) ReadActiveEffectsJson(p, effectsJson, standingStone);

    std::string j = "{\"id\":" + JsonStr(FormIdHex(me.baseId ? me.baseId : 7)) +
                    ",\"name\":" + JsonStr(PlayerName()) +
                    ",\"race\":" + JsonStr(me.race.empty() ? "Nord" : me.race) +
                    ",\"gender\":" + JsonStr(me.female ? "female" : "male") +
                    ",\"level\":" + std::to_string((std::max)(1, me.level)) +
                    ",\"gold\":" + std::to_string(goldCount) +
                    ",\"perk_points\":" + std::to_string(perkPoints) +
                    ",\"is_sneaking\":" + ((p && Sneaking(p)) ? "true" : "false") +
                    ",\"bounty\":" + std::to_string(totalBounty) +
                    ",\"hold_bounties\":" + holdBountiesJson +
                    ",\"cell\":" + JsonStr(CellName()) +
                    ",\"factions\":" + facs +
                    ",\"skills\":" + skillsMap +
                    ",\"skills_list\":" + skillsList +
                    ",\"perks\":" + (p ? ReadPerksJson(p) : "[]") +
                    ",\"shouts\":" + ReadShoutsJson() +
                    ",\"active_effects\":" + effectsJson +
                    ",\"standing_stone\":" + JsonStr(standingStone) +
                    ",\"active_quests\":" + ActiveQuestsJson() +
                    ",\"companions\":" + CompanionsJson() +
                    ",\"bodies_near\":" + BodiesNearJson() +
                    ",\"equipment\":" + EquipJson(items) +
                    ",\"inventory\":" + InvJson(items, 200);

    if (!hpJson.empty()) j += ",\"health\":" + hpJson;
    else j += ",\"health\":{\"current\":" + Num(me.health) + "}";
    if (!mpJson.empty()) j += ",\"magicka\":" + mpJson;
    if (!spJson.empty()) j += ",\"stamina\":" + spJson;
    if (haveSouls) j += ",\"dragon_souls\":" + Num((std::max)(0.0, soulsVal));
    if (haveCwMax && cwMax > 0.0) {
        j += ",\"carry_weight\":{\"current\":" + Num(haveCwCur ? cwCur : 0.0) + ",\"max\":" + Num(cwMax) + "}";
    }
    return j + "}";
}

std::string TargetDataJson(const ActorInfo& a) {
    std::string dummy;
    std::string facs = a.ref ? ReadFactionsJson(a.ref, false, dummy) : "[]";
    auto items = a.ref ? ActorItems(a.ref) : std::vector<InvItem>{};
    std::string j = "{\"id\":" + JsonStr(FormIdHex(a.baseId)) + ",\"refId\":" + JsonStr(FormIdHex(a.refId)) +
                    ",\"instance_id\":" + JsonStr(FormIdHex(a.refId)) + ",\"formId\":" + JsonStr("0x" + FormIdHex(a.baseId)) +
                    ",\"name\":" + JsonStr(a.name) + ",\"entityType\":" + JsonStr(a.creature ? "creature" : "npc") +
                    ",\"type\":" + JsonStr(a.creature ? "Creature" : "NPC") +
                    ",\"race\":" + JsonStr(a.race) + ",\"gender\":" + JsonStr(a.creature ? "" : (a.female ? "female" : "male")) +
                    ",\"class\":" + JsonStr(a.className) + ",\"faction\":" + JsonStr(a.primaryFaction) +
                    ",\"factions\":" + facs + ",\"level\":" + std::to_string(a.level) +
                    ",\"voice_type\":" + JsonStr(a.voiceTypeId ? FormIdHex(a.voiceTypeId) : "") +
                    ",\"stats\":{\"health\":{\"current\":" + Num(a.health) + "}}" +
                    ",\"isDead\":" + (a.dead ? "true" : "false") +
                    ",\"isTeammate\":" + (a.teammate ? "true" : "false") +
                    ",\"equipment\":" + EquipJson(items) + ",\"inventory\":" + InvJson(items, 32);
    if (a.disposition >= 0) j += ",\"disposition\":" + Num(a.disposition);
    return j + "}";
}

std::string NearbyJson(float radius) {
    auto list = NearbyActors(radius, 32);
    TESObjectREFR* player = Player();
    std::string j = "[";
    bool first = true;
    for (std::size_t i = 0; i < list.size(); ++i) {
        const ActorInfo& a = list[i];
        if (player && !SamePlace(a.ref, player)) continue;
        if (!first) j += ",";
        first = false;
        NiPoint3 pos = RefPos(a.ref);
        j += "{\"id\":" + JsonStr(FormIdHex(a.baseId)) + ",\"refId\":" + JsonStr(FormIdHex(a.refId)) +
             ",\"instance_id\":" + JsonStr(FormIdHex(a.refId)) + ",\"formId\":" + JsonStr("0x" + FormIdHex(a.baseId)) +
             ",\"name\":" + JsonStr(a.name) + ",\"entityType\":" + JsonStr(a.creature ? "creature" : "npc") +
             ",\"type\":" + JsonStr(a.creature ? "Creature" : "NPC") +
             ",\"race\":" + JsonStr(a.race) + ",\"gender\":" + JsonStr(a.creature ? "" : (a.female ? "female" : "male")) +
             ",\"class\":" + JsonStr(a.className) + ",\"faction\":" + JsonStr(a.primaryFaction) +
             ",\"level\":" + std::to_string(a.level) + ",\"voice_type\":" + JsonStr(a.voiceTypeId ? FormIdHex(a.voiceTypeId) : "") +
             ",\"stats\":{\"health\":{\"current\":" + Num(a.health) + "}},\"isDead\":" + (a.dead ? "true" : "false") +
             ",\"isTeammate\":" + (a.teammate ? "true" : "false") +
             ",\"position\":{\"x\":" + Num(pos.x) + ",\"y\":" + Num(pos.y) + ",\"z\":" + Num(pos.z) + "}" +
             ",\"distance\":" + Num(a.distance) + ",\"proximity\":" + JsonStr(a.distance < 300 ? "close" : "vicinity") + "}";
    }
    return j + "]";
}

using LeHasLOSFn = bool(__cdecl*)(TESObjectREFR* source, TESObjectREFR* target, std::uint8_t* unk1);
constexpr std::uintptr_t kHasLOS = 0x008C0FA0;

bool HasLineOfSight(TESObjectREFR* from, TESObjectREFR* to) {
    if (!from || !to) return false;
    const float d = Dist(from, to);
    if (d > 1500.0f) return false;
    if (FormTypeOf(from) != kFormType_Character) return d <= 450.0f;
    try {
        std::uint8_t unk = 0;
        return reinterpret_cast<LeHasLOSFn>(kHasLOS)(from, to, &unk);
    } catch (...) {
        return d <= 450.0f;
    }
}

bool Detects(TESObjectREFR* who, TESObjectREFR* target) {
    if (!who || !target) return false;
    if (Dist(who, target) > 650.0f) return false;
    return HasLineOfSight(who, target);
}

bool InCombat(TESObjectREFR* ref) {
    if (!ref) return false;
    try { return reinterpret_cast<PapyrusActorBoolFn>(addr::kPapyrusActorIsInCombat)(nullptr, 0, ref); } catch (...) { return false; }
}

bool WeaponOut(TESObjectREFR* ref) {
    if (!ref) return false;
    try { return reinterpret_cast<PapyrusActorBoolFn>(addr::kPapyrusActorIsWeaponDrawn)(nullptr, 0, ref); } catch (...) { return false; }
}

bool Sneaking(TESObjectREFR* ref) {
    if (!ref) return false;
    try { return reinterpret_cast<ThisBoolFn>(addr::kActorIsSneaking)(ref); } catch (...) { return false; }
}

bool Talking(TESObjectREFR* ref) {
    if (!ref || FormTypeOf(ref) != kFormType_Character) return false;
    double res = 0.0;
    try {
        reinterpret_cast<EvalFn>(addr::kCmdIsTalkingEval)(ref, nullptr, nullptr, &res);
    } catch (...) {
        return false;
    }
    return res > 0.5;
}

bool Sleeping(TESObjectREFR* ref) {
    if (!ref || FormTypeOf(ref) != kFormType_Character) return false;
    try {
        return reinterpret_cast<PapyrusActorIntFn>(addr::kPapyrusActorGetSleepState)(nullptr, 0, ref) != 0;
    } catch (...) {
        return false;
    }
}

bool UsingFurniture(TESObjectREFR* ref) {
    if (!ref || FormTypeOf(ref) != kFormType_Character) return false;
    try {
        return reinterpret_cast<PapyrusActorIntFn>(addr::kPapyrusActorGetSitState)(nullptr, 0, ref) != 0 ||
               Sleeping(ref);
    } catch (...) {
        return Sleeping(ref);
    }
}

namespace {
void* RefCell(TESObjectREFR* ref) {
    if (!ref) return nullptr;
    try {
        // TESObjectREFR::parentCell is +0x40 in Skyrim LE 1.9.32.
        return *reinterpret_cast<void**>(reinterpret_cast<std::uint8_t*>(ref) + 0x40);
    } catch (...) {
        return nullptr;
    }
}

void* RefWorld(TESObjectREFR* ref) {
    if (!ref) return nullptr;
    try { return reinterpret_cast<ThisFormFn>(addr::kRefGetWorldspace)(ref); } catch (...) { return nullptr; }
}
}  // namespace

bool SameInteriorCell(TESObjectREFR* a, TESObjectREFR* b) {
    void* ca = RefCell(a);
    void* cb = RefCell(b);
    return ca && cb && ca == cb && RefWorld(a) == nullptr && RefWorld(b) == nullptr;
}

bool SamePlace(TESObjectREFR* a, TESObjectREFR* b) {
    void* ca = RefCell(a);
    void* cb = RefCell(b);
    if (!ca || !cb) return false;
    if (ca == cb) return true;
    void* wa = RefWorld(a);
    void* wb = RefWorld(b);
    return wa && wb && wa == wb;
}

namespace {
struct SayGates {
    std::uint32_t infos = 0;
    std::uint32_t selectedInfo = 0;
    std::uint32_t questPending = 0;
    std::uint32_t procLevel = 0xFF;
    std::uint32_t player584 = 0;
    std::uint8_t questFlags = 0;
    bool haveQuest = false;
};
SayGates g_lastGates;

std::uint32_t g_sayProbeRef = 0;
std::uint64_t g_sayProbeAt = 0;
int g_sayProbeStage = 0;
bool g_sayProbeTalked = false;

std::string SayRefusalReason(const SayGates& g) {
    char buf[200];
    if (!g.haveQuest) return "SentTopic has no owning quest";
    if (!(g.questFlags & 1U)) return "quest SentQ is not running";
    if (g.questFlags & 0x80U) return "quest SentQ is in stage-wait";
    if (g.questPending) return "quest SentQ is still starting";
    if (!g.infos) return "SentTopic has no INFO lines loaded";
    if (!g.selectedInfo) {
        std::snprintf(buf, sizeof(buf), "no SentTopic line passed its conditions (%u lines)", g.infos);
        return buf;
    }
    if (g.procLevel != 0) {
        std::snprintf(buf, sizeof(buf), "speaker is not in high AI process (level %u)", g.procLevel);
        return buf;
    }
    std::snprintf(buf, sizeof(buf), "line %08X was selected but the engine did not start speaking it (player584=%08X)",
                  g.selectedInfo, g.player584);
    return buf;
}

void RunSayProbe() {
    if (!g_sayProbeRef) return;
    const std::uint64_t elapsed = NowMs() - g_sayProbeAt;
    const std::uint64_t due = g_sayProbeStage == 0 ? 300 : 1500;
    if (elapsed < due) return;
    auto* speaker = static_cast<TESObjectREFR*>(LookupForm(g_sayProbeRef));
    const bool talking = Talking(speaker);
    g_sayProbeTalked = g_sayProbeTalked || talking;
    Log("NPC voice probe: speaker=%08X talking=%d %llums after native Say", g_sayProbeRef, talking ? 1 : 0,
        static_cast<unsigned long long>(elapsed));
    if (++g_sayProbeStage < 2) return;
    if (!g_sayProbeTalked) {
        const std::string reason = SayRefusalReason(g_lastGates);
        Log("NPC voice WARN: initial Say probe saw talking=0 for %08X (%s)", g_sayProbeRef, reason.c_str());
    }
    g_sayProbeRef = 0;
}
}  // namespace

double GameHour() {
    double res = 0.0;
    try {
        reinterpret_cast<EvalFn>(addr::kCmdGetCurrentTimeEval)(Player(), nullptr, nullptr, &res);
    } catch (...) {
        res = 0.0;
    }
    return res;
}

std::string GameTimeText() {
    double h = GameHour();
    if (h <= 0.0 || h >= 24.0) return "";
    int hour = static_cast<int>(h);
    int minute = static_cast<int>((h - hour) * 60.0);
    char buf[16];
    std::snprintf(buf, sizeof(buf), "%02d:%02d", hour, minute);
    return buf;
}

std::string RefKind(TESObjectREFR* ref, std::string& displayName) {
    displayName.clear();
    if (!ref) return "";
    try {
        void* base = RefBase(ref);
        if (!base) return "";
        displayName = SafeStr(reinterpret_cast<ThisStrFn>(addr::kRefGetReferenceName)(ref));
        if (displayName.empty()) displayName = FormFullName(base);
        if (FormTypeOf(ref) == kFormType_Character) {
            return reinterpret_cast<PapyrusActorBoolFn>(addr::kPapyrusActorIsDead)(nullptr, 0, ref) ? "corpse" : "actor";
        }
        std::uint8_t bt = FormTypeOf(base);
        if (bt == kFormType_Container) return "container";
        if (bt == kFormType_Book) return "book";
        if (bt == kFormType_Note) return "note";
        if (bt == kFormType_Door) return "door";
        if (IsCarryable(bt)) return "item";
    } catch (...) {
    }
    return "";
}

std::vector<QuestStage> RunningQuestStages() {
    std::vector<QuestStage> out;
    for (const ActiveQuestInfo& q : CollectRunningQuests(64)) {
        out.push_back({q.questPtr, q.title, q.stage});
    }
    return out;
}

float* FindSentientGlobal(std::uint32_t* outModIndex, std::uint32_t* outTopicFormId) {
    if (outModIndex) *outModIndex = 0;
    if (outTopicFormId) *outTopicFormId = 0;
    for (std::uint32_t idx = 1; idx < 0xFF; ++idx) {
        std::uint32_t gfid = (idx << 24) | 0x000800U;
        std::uint32_t tfid = (idx << 24) | 0x000802U;
        void* gform = LookupForm(gfid);
        void* tform = LookupForm(tfid);
        if (gform && tform && FormTypeOf(gform) == kFormType_Global && FormTypeOf(tform) == kFormType_Topic) {
            std::string edid = FormEditorId(gform);
            if (edid.empty() || _stricmp(edid.c_str(), "SentSlot") == 0) {
                if (outModIndex) *outModIndex = idx;
                if (outTopicFormId) *outTopicFormId = tfid;
                void* quest = LookupForm((idx << 24) | 0x000801U);
                if (quest && FormTypeOf(quest) == kFormType_Quest) {
                    std::uint16_t qflags = 0;
                    try {
                        qflags = *reinterpret_cast<const std::uint16_t*>(static_cast<const std::uint8_t*>(quest) + 0x80);
                    } catch (...) {
                    }
                    Log("NPC voice: SentQ %08X flags=%04X running=%d", FormIdOf(quest), qflags, (qflags & 1U) ? 1 : 0);
                } else {
                    Log("NPC voice ERROR: SentQ %08X not found; Say has no quest to pick SentTopic lines from",
                        (idx << 24) | 0x000801U);
                }
                return reinterpret_cast<float*>(static_cast<std::uint8_t*>(gform) + 0x20);
            }
        }
    }
    return nullptr;
}

namespace {
void LogSayGates(TESObjectREFR* speaker, void* topic) {
    const auto* t = static_cast<const std::uint8_t*>(topic);
    std::uint32_t topicFlags = 0, infoCount = 0, firstInfo = 0, questId = 0, questPending = 0, procLevel = 0xFF;
    std::uint32_t playerDialogue = 0;
    std::uint8_t questFlags = 0;
    try {
        topicFlags = *reinterpret_cast<const std::uint32_t*>(t + 0x08);
        infoCount = *reinterpret_cast<const std::uint32_t*>(t + 0x30);
        auto* const* infos = *reinterpret_cast<void* const* const*>(t + 0x2C);
        if (infos && infoCount) firstInfo = FormIdOf(infos[0]);
        const auto* quest = *reinterpret_cast<const std::uint8_t* const*>(t + 0x28);
        if (quest) {
            questId = FormIdOf(quest);
            questFlags = quest[0x80];
            questPending = *reinterpret_cast<const std::uint32_t*>(quest + 0x148);
        }
        const auto* proc = *reinterpret_cast<const std::uint8_t* const*>(reinterpret_cast<const std::uint8_t*>(speaker) + 0x88);
        if (proc) procLevel = proc[0x9B];
        if (TESObjectREFR* pl = Player())
            playerDialogue = *reinterpret_cast<const std::uint32_t*>(reinterpret_cast<const std::uint8_t*>(pl) + 0x584);
    } catch (...) {
        Log("NPC voice gates: read faulted");
    }
    g_lastGates.infos = infoCount;
    g_lastGates.selectedInfo = firstInfo;
    g_lastGates.questPending = questPending;
    g_lastGates.procLevel = procLevel;
    g_lastGates.player584 = playerDialogue;
    g_lastGates.questFlags = questFlags;
    g_lastGates.haveQuest = questId != 0;
    Log("NPC voice gates: topicFlags=%08X infos=%u firstInfo=%08X quest=%08X questFlags=%02X questPending=%08X "
        "speakerProcLevel=%u player584=%08X",
        topicFlags, infoCount, firstInfo, questId, questFlags, questPending, procLevel, playerDialogue);
}
}  // namespace

bool EngineInVanillaScene(std::uint32_t refId) {
    if (!refId || !g_okGetCurrentScene) return true;  // fail closed so vanilla quest scenes are never frozen
    try {
        auto* ref = static_cast<TESObjectREFR*>(LookupForm(refId));
        if (!ref) return false;
        void* scene = reinterpret_cast<PapyrusGetSceneFn>(addr::kPapyrusGetCurrentScene)(nullptr, 0, ref);
        return scene != nullptr;
    } catch (...) {
        return true;
    }
}

void EngineSilenceVanillaSpeech(std::uint32_t speakerRefId) {
    if (!speakerRefId || !g_okGetCurrentScene) return;
    try {
        auto* speaker = static_cast<TESObjectREFR*>(LookupForm(speakerRefId));
        if (!speaker) return;
        using LeSceneStopFn = void (__cdecl*)(void*, std::uint32_t, void*);
        void* scene = reinterpret_cast<PapyrusGetSceneFn>(addr::kPapyrusGetCurrentScene)(nullptr, 0, speaker);
        if (scene) {
            Log("LE silencing active vanilla scene %08X on speaker %08X", FormIdOf(scene), speakerRefId);
            reinterpret_cast<LeSceneStopFn>(addr::kPapyrusSceneStop)(nullptr, 0, scene);
        }
    } catch (...) {
    }
}

bool EngineSpeakerBusy(std::uint32_t speakerRefId) {
    if (!speakerRefId) return false;
    return Talking(static_cast<TESObjectREFR*>(LookupForm(speakerRefId)));
}

bool EngineSpeakTopic(std::uint32_t speakerRefId, std::uint32_t topicFormId, bool /*toPlayer*/) {
    try {
        auto* speaker = static_cast<TESObjectREFR*>(LookupForm(speakerRefId));
        void* topic = LookupForm(topicFormId);
        TESObjectREFR* player = Player();
        if (!speaker || !topic || FormTypeOf(topic) != kFormType_Topic ||
            !IsLivingActor(speaker) || (player && !SamePlace(speaker, player))) return false;
        LogSayGates(speaker, topic);
        reinterpret_cast<PapyrusSayFn>(addr::kPapyrusSay)(nullptr, 0, speaker, topic, nullptr, false);
        g_sayProbeRef = speakerRefId;
        g_sayProbeAt = NowMs();
        g_sayProbeStage = 0;
        g_sayProbeTalked = false;
        return true;
    } catch (...) {
        return false;
    }
}

bool EngineRunConsoleCommand(const char* command, std::uint32_t targetRefId) {
    if (!command || !command[0]) return false;
    try {
        alignas(8) std::uint8_t scriptBuf[0x80] = {};
        alignas(8) std::uint8_t compiler[0x20] = {};
        auto* target = targetRefId ? static_cast<TESObjectREFR*>(LookupForm(targetRefId)) : nullptr;
        reinterpret_cast<void (__thiscall*)(void*)>(addr::kScriptCtor)(scriptBuf);
        reinterpret_cast<void (__thiscall*)(void*)>(addr::kScriptMarkTemp)(scriptBuf);
        reinterpret_cast<void (__thiscall*)(void*, const char*)>(addr::kScriptSetText)(scriptBuf, command);
        reinterpret_cast<void (__thiscall*)(void*, void*, int, TESObjectREFR*)>(addr::kScriptCompileAndRun)(
            scriptBuf, compiler, 1, target);
        reinterpret_cast<void (__thiscall*)(void*)>(addr::kScriptDtor)(scriptBuf);
        return true;
    } catch (...) {
        return false;
    }
}

namespace {
void* ApproachQuest() {
    const std::uint32_t mod = LookupLoadedModIndex("Sentient.esp");
    if (mod == 0xFF) return nullptr;
    void* quest = LookupForm((mod << 24) | 0x820);
    return quest && FormTypeOf(quest) == kFormType_Quest ? quest : nullptr;
}

void* SceneHoldQuest() {
    const auto mod = LookupLoadedModIndex("Sentient.esp");
    if (mod == 0xFF) return nullptr;
    void* quest = LookupForm((mod << 24) | 0x822);
    return quest && FormTypeOf(quest) == kFormType_Quest ? quest : nullptr;
}

bool ApproachQuestRunning(void* quest) {
    using Fn = bool (__cdecl*)(void*, std::uint32_t, void*);
    return reinterpret_cast<Fn>(addr::kPapyrusQuestIsRunning)(nullptr, 0, quest);
}

void* ApproachAlias(void* quest, std::uint32_t slot) {
    using Fn = void* (__cdecl*)(void*, std::uint32_t, void*, std::uint32_t);
    return reinterpret_cast<Fn>(addr::kPapyrusQuestGetAlias)(nullptr, 0, quest, slot);
}

TESObjectREFR* ApproachAliasRef(void* alias) {
    using Fn = TESObjectREFR* (__cdecl*)(void*, std::uint32_t, void*);
    return alias ? reinterpret_cast<Fn>(addr::kPapyrusAliasGetReference)(nullptr, 0, alias) : nullptr;
}

bool FillApproachAlias(void* alias, TESObjectREFR* ref) {
    if (!alias || !ref) return false;
    using Fn = void (__cdecl*)(void*, std::uint32_t, void*, TESObjectREFR*);
    reinterpret_cast<Fn>(addr::kPapyrusAliasForceRefTo)(nullptr, 0, alias, ref);
    return ApproachAliasRef(alias) == ref;
}

void ClearApproachAlias(void* alias) {
    if (!alias) return;
    using Fn = void (__cdecl*)(void*, std::uint32_t, void*);
    reinterpret_cast<Fn>(addr::kPapyrusAliasClear)(nullptr, 0, alias);
}

// Temporary XMarker used as the walk-up destination. The anchor's exact post
// can sit on collision or off navmesh, so the walker travels to a spot just in
// front of the anchor on the walker's side instead. The anchor never moves.
std::uint32_t g_approachMarkerId = 0;
constexpr float kApproachSpotUnits = 95.0f;

TESObjectREFR* ApproachSpot(TESObjectREFR* walker, TESObjectREFR* anchor) {
    const NiPoint3 a = RefPos(anchor);
    const NiPoint3 w = RefPos(walker);
    const float dx = w.x - a.x, dy = w.y - a.y;
    const float len = std::hypot(dx, dy);
    if (!std::isfinite(len) || len < 1.0f) return nullptr;
    auto* marker = g_approachMarkerId ? static_cast<TESObjectREFR*>(LookupForm(g_approachMarkerId)) : nullptr;
    if (marker && !SamePlace(marker, anchor)) marker = nullptr;
    if (!marker) {
        auto* xmarker = LookupForm(0x0000003B);
        if (!xmarker) return nullptr;
        using PlaceFn = TESObjectREFR* (__cdecl*)(void*, std::uint32_t, TESObjectREFR*, void*, int, bool, bool);
        marker = reinterpret_cast<PlaceFn>(addr::kPapyrusPlaceAtMe)(nullptr, 0, anchor, xmarker, 1, false, false);
        if (!marker) return nullptr;
        g_approachMarkerId = FormIdOf(marker);
    }
    using PosFn = void (__cdecl*)(void*, std::uint32_t, TESObjectREFR*, float, float, float);
    reinterpret_cast<PosFn>(addr::kPapyrusSetPosition)(nullptr, 0, marker, a.x + dx / len * kApproachSpotUnits,
                                                       a.y + dy / len * kApproachSpotUnits, a.z);
    return marker;
}
}  // namespace

std::uint32_t EngineCurrentPackageId(std::uint32_t actorId) {
    try {
        auto* actor = static_cast<TESObjectREFR*>(LookupForm(actorId));
        if (!actor || FormTypeOf(actor) != kFormType_Character) return 0;
        using Fn = void* (__cdecl*)(void*, std::uint32_t, TESObjectREFR*);
        void* pkg = reinterpret_cast<Fn>(addr::kPapyrusGetCurrentPackage)(nullptr, 0, actor);
        return pkg ? FormIdOf(pkg) : 0;
    } catch (...) {
        return 0;
    }
}

bool EngineStartSceneHold(std::uint32_t refId) {
    try {
        void* quest = SceneHoldQuest();
        if (!quest) return false;
        if (!ApproachQuestRunning(quest)) {
            EngineRunConsoleCommand("StartQuest SentientLESceneHoldQuest");
            if (!ApproachQuestRunning(quest)) return false;
        }
        auto* actor = static_cast<TESObjectREFR*>(LookupForm(refId));
        if (!actor || FormTypeOf(actor) != kFormType_Character) return false;
        unsigned freeSlot = 5;
        for (unsigned slot = 0; slot < 5; ++slot) {
            auto* occupant = ApproachAliasRef(ApproachAlias(quest, slot));
            if (occupant == actor) return true;
            if (!occupant && freeSlot == 5) freeSlot = slot;
        }
        if (freeSlot == 5) return false;
        auto* actorAlias = ApproachAlias(quest, freeSlot);
        auto* spotAlias = ApproachAlias(quest, freeSlot + 5);
        if (!actorAlias || !spotAlias) return false;
        auto* marker = ApproachAliasRef(spotAlias);
        if (marker && !SamePlace(marker, actor)) {
            const auto oldMarker = FormIdOf(marker);
            ClearApproachAlias(spotAlias);
            EngineRunConsoleCommand("MarkForDelete", oldMarker);
            marker = nullptr;
        }
        if (!marker) {
            auto* xmarker = LookupForm(0x3B);
            if (!xmarker) return false;
            using PlaceFn = TESObjectREFR* (__cdecl*)(void*, std::uint32_t, TESObjectREFR*, void*, int, bool, bool);
            marker = reinterpret_cast<PlaceFn>(addr::kPapyrusPlaceAtMe)(nullptr, 0, actor, xmarker, 1, false, false);
            if (!marker || !FillApproachAlias(spotAlias, marker)) return false;
        }
        const auto p = RefPos(actor);
        using PosFn = void (__cdecl*)(void*, std::uint32_t, TESObjectREFR*, float, float, float);
        reinterpret_cast<PosFn>(addr::kPapyrusSetPosition)(nullptr, 0, marker, p.x, p.y, p.z);
        if (!FillApproachAlias(actorAlias, actor)) return false;
        EngineRunConsoleCommand("EvaluatePackage", refId);
        Log("Scene hold package assigned: actor=%08X slot=%u current=%08X", refId, freeSlot, EngineCurrentPackageId(refId));
        return true;
    } catch (...) {
        return false;
    }
}

void EngineEndSceneHold(std::uint32_t refId) {
    try {
        void* quest = SceneHoldQuest();
        if (!quest || !ApproachQuestRunning(quest)) return;
        for (unsigned slot = 0; slot < 5; ++slot) {
            auto* alias = ApproachAlias(quest, slot);
            auto* actor = ApproachAliasRef(alias);
            if (!actor || FormIdOf(actor) != refId) continue;
            ClearApproachAlias(alias);
            Log("Scene hold package released: actor=%08X slot=%u", refId, slot);
        }
    } catch (...) {
        Log("Scene hold release failed: actor=%08X", refId);
    }
}

void EnginePrepareNpcApproach() {
    try {
        if (void* hold = SceneHoldQuest()) {
            if (!ApproachQuestRunning(hold)) EngineRunConsoleCommand("StartQuest SentientLESceneHoldQuest");
            if (ApproachQuestRunning(hold)) {
                for (unsigned slot = 0; slot < 5; ++slot) {
                    auto* alias = ApproachAlias(hold, slot);
                    if (auto* actor = ApproachAliasRef(alias)) {
                        const auto id = FormIdOf(actor);
                        ClearApproachAlias(alias);
                        EngineRunConsoleCommand("EvaluatePackage", id);
                    }
                }
            }
        }
        void* quest = ApproachQuest();
        if (!quest) {
            Log("Scene travel unavailable: SentientLEApproachQuest missing");
            return;
        }
        if (!ApproachQuestRunning(quest)) {
            EngineRunConsoleCommand("StartQuest SentientLEApproachQuest");
            Log("Scene travel quest start requested");
            return;
        }
        // Clear any temporary walkers restored from a save before allowing a
        // new gather. Clear the anchor last so their target remains valid.
        for (std::uint32_t slot = 4; slot > 0; --slot) {
            void* alias = ApproachAlias(quest, slot);
            if (auto* ref = ApproachAliasRef(alias)) {
                const auto id = FormIdOf(ref);
                ClearApproachAlias(alias);
                EngineRunConsoleCommand("EvaluatePackage", id);
            }
        }
        void* anchor = ApproachAlias(quest, 0);
        if (ApproachAliasRef(anchor)) ClearApproachAlias(anchor);
    } catch (...) {
        Log("Scene travel quest preparation fault");
    }
}

bool EngineStartNpcApproach(std::uint32_t walkerId, std::uint32_t anchorId) {
    if (!walkerId || !anchorId || walkerId == anchorId) return false;
    try {
        auto* walker = static_cast<TESObjectREFR*>(LookupForm(walkerId));
        auto* anchor = static_cast<TESObjectREFR*>(LookupForm(anchorId));
        if (!walker || !anchor || FormTypeOf(walker) != kFormType_Character ||
            FormTypeOf(anchor) != kFormType_Character || !SamePlace(walker, anchor) ||
            Sleeping(walker) || InCombat(walker) || EngineInVanillaScene(walkerId)) return false;
        void* quest = ApproachQuest();
        if (!quest || !ApproachQuestRunning(quest)) return false;
        void* target = ApproachAlias(quest, 0);
        TESObjectREFR* spot = ApproachAliasRef(target);
        if (!spot) {
            try { spot = ApproachSpot(walker, anchor); } catch (...) { spot = nullptr; }
        }
        if (!spot) spot = anchor;
        if (ApproachAliasRef(target) != spot && !FillApproachAlias(target, spot)) return false;
        Log("Scene travel target: %s for anchor %08X", spot == anchor ? "anchor post" : "marker in front of anchor",
            anchorId);
        for (std::uint32_t slot = 1; slot <= 4; ++slot) {
            void* alias = ApproachAlias(quest, slot);
            if (!alias || ApproachAliasRef(alias) || !FillApproachAlias(alias, walker)) continue;
            EngineRunConsoleCommand("EvaluatePackage", walkerId);
            Log("Scene travel package assigned: %08X -> %08X slot=%u", walkerId, anchorId, slot);
            return true;
        }
        return false;
    } catch (...) {
        Log("Scene walk native request fault: %08X -> %08X", walkerId, anchorId);
        return false;
    }
}

void EngineEndNpcApproach(std::uint32_t walkerId) {
    if (!walkerId) return;
    try {
        void* quest = ApproachQuest();
        if (!quest || !ApproachQuestRunning(quest)) return;
        bool anyWalkers = false;
        for (std::uint32_t slot = 1; slot <= 4; ++slot) {
            void* alias = ApproachAlias(quest, slot);
            auto* walker = ApproachAliasRef(alias);
            if (!walker) continue;
            if (FormIdOf(walker) == walkerId) {
                ClearApproachAlias(alias);
                Log("Scene travel package released: %08X slot=%u", walkerId, slot);
            } else {
                anyWalkers = true;
            }
        }
        if (!anyWalkers) {
            void* anchor = ApproachAlias(quest, 0);
            if (ApproachAliasRef(anchor)) ClearApproachAlias(anchor);
        }
    } catch (...) {
        Log("Scene walk native cleanup fault: %08X", walkerId);
    }
}

bool EngineSetSceneDontMove(std::uint32_t refId, bool hold) {
    try {
        auto* actor = static_cast<TESObjectREFR*>(LookupForm(refId));
        if (!actor || FormTypeOf(actor) != kFormType_Character) return false;
        using SetActorBoolFn = void (__cdecl*)(void*, std::uint32_t, TESObjectREFR*, bool);
        reinterpret_cast<SetActorBoolFn>(addr::kPapyrusActorSetDontMove)(nullptr, 0, actor, hold);
        return true;
    } catch (...) {
        return false;
    }
}

bool EngineTurnActorToward(const ActorInfo& actor, const ActorInfo& partner) {
    if (!actor.ref || !partner.ref || !actor.refId) return false;
    const NiPoint3 from = RefPos(actor.ref);
    const NiPoint3 to = RefPos(partner.ref);
    const float dx = to.x - from.x;
    const float dy = to.y - from.y;
    if (!std::isfinite(dx) || !std::isfinite(dy) || std::hypot(dx, dy) < 1.0f) return false;
    constexpr float kDegreesPerRadian = 57.2957795f;
    const float heading = std::atan2(dx, dy) * kDegreesPerRadian;
    char command[64];
    std::snprintf(command, sizeof(command), "SetAngle Z %.2f", heading < 0 ? heading + 360.0f : heading);
    const bool sent = EngineRunConsoleCommand(command, actor.refId);
    Log("Scene body turn: %08X -> %08X yaw=%.1f dispatched=%d",
        actor.refId, partner.refId, heading, sent ? 1 : 0);
    return sent;
}

void EngineHudMessage(const std::string& text, float /*seconds*/) {
    if (text.empty()) return;
    try {
        reinterpret_cast<HudNotifFn>(addr::kHudNotification)(text.c_str(), nullptr, false);
    } catch (...) {
    }
}

namespace {
std::string g_lastSentientSubtitle;
const char* g_subtitleReadPath = nullptr;
int g_subtitleProbes = 0;
const char* const kSubtitleReadPaths[] = {
    "_root.HUDMovieBaseInstance.SubtitleText.text",
    "_root.HUDMovieBaseInstance.SubtitleTextHolder.SubtitleText.text",
    "_root.HUDMovieBaseInstance.SubtitleText.htmlText",
};

bool ReadHudString(GFxMovieViewLE* view, const char* path, std::string& out) {
    GFxValueLE value{};
    if (!view->GetVariable(&value, path)) return false;
    if ((value.type & 0x8F) != 4) return false;
    const char* s = (value.type & 0x40) ? *reinterpret_cast<const char* const*>(value.data.string) : value.data.string;
    if (!s) return false;
    out = s;
    return true;
}

void ProveSubtitleReadBack(GFxMovieViewLE* view, const std::string& shown) {
    if (g_subtitleReadPath || g_subtitleProbes >= 3) return;
    ++g_subtitleProbes;
    for (const char* path : kSubtitleReadPaths) {
        std::string got;
        if (ReadHudString(view, path, got) && got == shown) {
            g_subtitleReadPath = path;
            Log("Vanilla dialogue capture on: HUD subtitle reads back at %s", path);
            return;
        }
    }
    if (g_subtitleProbes >= 3) Log("Vanilla dialogue capture off: no HUD path read back Sentient's own subtitle");
}
}  // namespace

bool EngineEnemyTarget(ActorInfo& actor) {
    auto* player = Player();
    if (!player) return false;
    try {
        // Skyrim LE PlayerCharacter::targetHandle, also used by SKSE EnemyHealth.
        const auto handle = *reinterpret_cast<const std::uint32_t*>(
            reinterpret_cast<const std::uint8_t*>(player) + 0x618);
        auto resolve = [&](std::uint32_t h) {
            if (!h || h == 0xFFFFFFFF) return false;
            auto* ref = LookupRefHandle(h);
            if (!ref) return false;
            bool valid = false;
            try { valid = ref != player && IsLivingActor(ref) && Describe(ref, actor); } catch (...) {}
            ReleaseRefFromHandle(ref);
            return valid;
        };
        if (resolve(handle)) return true;
        // SKSE LE EnemyHealth::GetTarget falls back to the HUD component's own handle.
        const std::uint8_t* menu = nullptr;
        if (!FindOpenMenuMovieView("HUD Menu", &menu) || !menu) return false;
        auto components = *reinterpret_cast<const std::uint8_t* const* const*>(menu + 0x20);
        const auto count = *reinterpret_cast<const std::uint32_t*>(menu + 0x28);
        if (!components || count > 128) return false;
        for (std::uint32_t i = 0; i < count; ++i) {
            auto* component = components[i];
            if (!component) continue;
            auto vtable = *reinterpret_cast<const std::uintptr_t* const*>(component);
            if (!vtable || !vtable[-1]) continue;
            const auto* locator = reinterpret_cast<const std::uintptr_t*>(vtable[-1]);
            if (locator[3] == 0x012B2FE0) // SKSE 1.7.3 RTTI_EnemyHealth
                return resolve(*reinterpret_cast<const std::uint32_t*>(component + 0x20));
        }
        return false;
    } catch (...) { return false; }
}

void EngineUpdateCrosshairName(std::uint32_t refId, const std::string& vanillaName,
                               const std::string& customName, bool enemy) {
    struct Field {
        const char* path;
        std::string original, shown;
        GFxMovieViewLE* view = nullptr;
    };
    static Field fields[] = {
        {"_root.HUDMovieBaseInstance.EnemyHealth_mc.BracketsInstance.RolloverNameInstance.text", {}, {}},
        {"_root.HUDMovieBaseInstance.RolloverNameInstance.text", {}, {}},
        {"_root.HUDMovieBaseInstance.RolloverText.text", {}, {}},
        {"_root.HUDMovieBaseInstance.RolloverButton_tf.text", {}, {}},
        {"_root.HUDMovieBaseInstance.ActivateButton_tf.text", {}, {}},
    };
    try {
        auto* view = static_cast<GFxMovieViewLE*>(FindOpenMenuMovieView("HUD Menu"));
        for (auto& f : fields) {
            if (enemy != (&f == fields)) continue;
            if (view != f.view) { f.view = view; f.shown.clear(); }
            if (!view || (!refId && f.shown.empty())) continue;
            std::string current;
            if (!ReadHudString(view, f.path, current)) continue;
            const bool ours = !f.shown.empty() && current == f.shown;
            if (!ours) { f.shown.clear(); f.original = current; }
            if (enemy && refId && !customName.empty() && customName != vanillaName &&
                _stricmp(current.c_str(), vanillaName.c_str()) == 0) f.original = vanillaName;
            std::string next = f.original;
            if (refId && !customName.empty() && !vanillaName.empty() &&
                (next == vanillaName || next.ends_with(" " + vanillaName) ||
                 next.ends_with("\n" + vanillaName) || next.ends_with("\r" + vanillaName))) {
                next.replace(next.size() - vanillaName.size(), vanillaName.size(), customName);
            }
            if (current == next) continue;
            GFxValueLE value{};
            value.type = 4;
            value.data.string = next.c_str();
            view->SetVariable(f.path, &value, 0);
            f.shown = next == f.original ? "" : next;
        }
    } catch (...) {}
}

// Native Say can replace the HUD text asynchronously with its empty topic response.
void RepairVoiceSubtitle(const std::string& speaker, const std::string& text) {
    try {
        auto* view = static_cast<GFxMovieViewLE*>(FindOpenMenuMovieView("HUD Menu"));
        if (!view) return;
        const char* path = g_subtitleReadPath ? g_subtitleReadPath : kSubtitleReadPaths[0];
        std::string current;
        if (!ReadHudString(view, path, current)) return;
        const auto sep = current.find(':');
        const auto first = current.find_first_not_of(" \t\r\n", sep == std::string::npos ? 0 : sep + 1);
        const bool dots = first != std::string::npos &&
            (current.find_first_not_of(". \t\r\n", first) == std::string::npos ||
             current.compare(first, 3, "\xE2\x80\xA6") == 0 && current.size() == first + 3);
        if (!dots && (!current.empty() || text.empty())) return;
        const std::string full = text.empty() || speaker.empty() ? text : speaker + ": " + text;
        GFxValueLE replacement{};
        replacement.type = 4;
        replacement.data.string = full.c_str();
        view->SetVariable(path, &replacement, 0);
        if (!full.empty()) g_lastSentientSubtitle = full;
    } catch (...) {}
}

bool EngineSetHudSubtitle(const std::string& speaker, const std::string& text) {
    static bool s_subtitleVisible = false;
    try {
        if (text.empty() && !s_subtitleVisible) return true;
        auto* view = static_cast<GFxMovieViewLE*>(FindOpenMenuMovieView("HUD Menu"));
        if (!view) return false;
        if (text.empty()) {
            s_subtitleVisible = false;
            return view->Invoke("_root.HUDMovieBaseInstance.HideSubtitle", nullptr, static_cast<GFxValueLE*>(nullptr), 0U);
        }
        std::string full = speaker.empty() ? text : (speaker + ": " + text);
        GFxValueLE arg{};
        arg.type = 4;
        arg.data.string = full.c_str();
        s_subtitleVisible = view->Invoke("_root.HUDMovieBaseInstance.ShowSubtitle", nullptr, &arg, 1U);
        if (s_subtitleVisible) {
            g_lastSentientSubtitle = full;
            ProveSubtitleReadBack(view, full);
        }
        return s_subtitleVisible;
    } catch (...) {
        return false;
    }
}

void RelabelVanillaSubtitle(const std::string& expected, const std::string& replacement) {
    try {
        auto* view = static_cast<GFxMovieViewLE*>(FindOpenMenuMovieView("HUD Menu"));
        const char* path = g_subtitleReadPath ? g_subtitleReadPath : kSubtitleReadPaths[0];
        std::string current;
        if (!view || !ReadHudString(view, path, current) || current != expected) return;
        GFxValueLE value{};
        value.type = 4;
        value.data.string = replacement.c_str();
        view->SetVariable(path, &value, 0);
    } catch (...) {}
}

bool EngineReadHudSubtitle(std::string& speaker, std::string& text) {
    speaker.clear();
    text.clear();
    const char* path = g_subtitleReadPath ? g_subtitleReadPath : kSubtitleReadPaths[0];
    try {
        auto* view = static_cast<GFxMovieViewLE*>(FindOpenMenuMovieView("HUD Menu"));
        if (!view || !ReadHudString(view, path, text)) return false;
        if (text == g_lastSentientSubtitle) { text.clear(); return false; }
        return !text.empty();
    } catch (...) {
        text.clear();
        return false;
    }
}

}  // namespace sentai

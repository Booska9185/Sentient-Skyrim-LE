#include "world_events.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <map>
#include <set>
#include <vector>

#include "common.h"
#include "game_state.h"

namespace sentai {

namespace {

WorldEventSink g_sink;
const void* g_lastCell = nullptr;
std::string g_lastCellName;
bool g_wasInCombat = false;
std::map<std::uint32_t, std::pair<std::string, bool>> g_seenActors;
std::map<const void*, int> g_questStages;
bool g_questsPrimed = false;
double g_lastHour = -1.0;
std::uint64_t g_lastHourAt = 0;
std::uint64_t g_nextActorPoll = 0, g_nextQuestPoll = 0, g_nextSync = 0, g_nextTimePoll = 0, g_nextPose = 0;
bool g_activateDown = false;
int g_activateKey = 'E';

std::string g_lastActorName;
std::string g_lastContainerName;
bool g_lastContainerCorpse = false;
std::string g_lastBookName;
std::string g_lastNoteTitle;
bool g_wasBarterOpen = false;
bool g_wasBookOpen = false;
bool g_wasContainerOpen = false;
std::map<std::uint32_t, std::pair<std::string, int>> g_preMenuItems;
std::map<std::uint32_t, std::string> g_equippedIds;
bool g_equipPrimed = false;

void Record(const std::string& text) {
    if (g_sink.record && !text.empty()) g_sink.record(text);
    Log("Event: %s", text.c_str());
}

std::map<std::uint32_t, std::pair<std::string, int>> SnapshotPlayerItems() {
    std::map<std::uint32_t, std::pair<std::string, int>> snap;
    TESObjectREFR* player = Player();
    if (!player) return snap;
    for (const InvItem& it : ActorItems(player)) snap[it.formId] = {it.name, it.count};
    return snap;
}

std::string JoinComma(const std::vector<std::string>& list, std::size_t maxItems = 5) {
    std::string out;
    std::size_t n = (std::min)(list.size(), maxItems);
    for (std::size_t i = 0; i < n; ++i) out += (i ? ", " : "") + list[i];
    if (list.size() > maxItems) out += ", and more";
    return out;
}

std::string ResolveNearestNpcName() {
    if (!g_lastActorName.empty()) return g_lastActorName;
    if (TESObjectREFR* nearest = NearestActor(450.0f)) {
        ActorInfo info;
        if (Describe(nearest, info) && !info.name.empty()) return info.name;
    }
    return "a merchant";
}

void DiffContainerOrBarter(bool isBarter) {
    const EngineSpec& spec = GetEngineSpec();
    auto after = SnapshotPlayerItems();
    std::vector<std::string> gained, lost;
    int currencyDelta = 0;
    auto fmtQty = [](const std::string& name, int qty) { return qty > 1 ? (std::to_string(qty) + " " + name) : name; };

    for (const auto& kv : after) {
        int oldCount = 0;
        if (auto it = g_preMenuItems.find(kv.first); it != g_preMenuItems.end()) oldCount = it->second.second;
        int diff = kv.second.second - oldCount;
        if ((kv.first & 0x00FFFFFFU) == 0x0000000FU) {
            currencyDelta += diff;
        } else if (diff > 0) {
            gained.push_back(fmtQty(kv.second.first, diff));
        }
    }
    for (const auto& kv : g_preMenuItems) {
        int newCount = 0;
        if (auto it = after.find(kv.first); it != after.end()) newCount = it->second.second;
        int diff = newCount - kv.second.second;
        if ((kv.first & 0x00FFFFFFU) == 0x0000000FU && newCount == 0) {
            currencyDelta += diff;
        } else if (diff < 0) {
            lost.push_back(fmtQty(kv.second.first, -diff));
        }
    }
    g_preMenuItems.clear();
    if (gained.empty() && lost.empty() && currencyDelta == 0) return;

    std::string me = PlayerName();
    std::string cell = CellName();
    if (isBarter) {
        std::string merchant = ResolveNearestNpcName();
        if (!gained.empty() && !lost.empty()) {
            std::string line = me + " traded with " + merchant + ": bought " + JoinComma(gained) + " and sold " + JoinComma(lost);
            if (currencyDelta < 0) line += " (net cost " + std::to_string(-currencyDelta) + " " + spec.currencyPlural + ")";
            else if (currencyDelta > 0) line += " (net profit " + std::to_string(currencyDelta) + " " + spec.currencyPlural + ")";
            Record(line + " in " + cell + ".");
        } else if (!gained.empty()) {
            std::string line = me + " bought " + JoinComma(gained) + " from " + merchant;
            if (currencyDelta < 0) line += " for " + std::to_string(-currencyDelta) + " " + spec.currencyPlural;
            Record(line + " in " + cell + ".");
        } else if (!lost.empty()) {
            std::string line = me + " sold " + JoinComma(lost) + " to " + merchant;
            if (currencyDelta > 0) line += " for " + std::to_string(currencyDelta) + " " + spec.currencyPlural;
            Record(line + " in " + cell + ".");
        } else {
            Record(me + " traded with " + merchant + " in " + cell + ".");
        }
        return;
    }

    if (currencyDelta > 0) gained.push_back(std::to_string(currencyDelta) + " " + spec.currencyItemName);
    else if (currencyDelta < 0) lost.push_back(std::to_string(-currencyDelta) + " " + spec.currencyItemName);
    std::string src = g_lastContainerName.empty() ? "a container" : (g_lastContainerCorpse ? "the corpse of " + g_lastContainerName : g_lastContainerName);
    if (!gained.empty()) Record(me + " took " + JoinComma(gained) + " from " + src + " in " + cell + ".");
    if (!lost.empty()) Record(me + " placed " + JoinComma(lost) + " in " + src + " in " + cell + ".");
}

// Resolve native subtitles independently of the first Sentient voice line.
std::string g_lastVanillaLine;
std::uint64_t g_nextSubtitlePollMs = 0;
std::uint64_t g_lastVanillaSeenAt = 0;

void PollVanillaDialogue() {
    const std::uint64_t now = NowMs();
    if (now < g_nextSubtitlePollMs) return;
    g_nextSubtitlePollMs = now + 180;
    std::string speakerName, line;
    if (!EngineReadHudSubtitle(speakerName, line)) {
        // Ambient NPC subtitles are shown without the Dialogue Menu.  Clear the
        // de-duplication latch after the subtitle has disappeared so a repeated
        // vanilla line can be learned again later.
        if (g_lastVanillaSeenAt && now - g_lastVanillaSeenAt > 1200) g_lastVanillaLine.clear();
        return;
    }
    g_lastVanillaSeenAt = now;
    const std::string original = line;
    const auto colon = line.find(':');
    const bool labeled = colon != std::string::npos && colon > 0 && colon < 90;
    if (labeled) {
        speakerName = line.substr(0, colon);
        line.erase(0, colon + 1);
    }
    while (!line.empty() && std::isspace(static_cast<unsigned char>(line.front()))) line.erase(line.begin());
    while (!line.empty() && std::isspace(static_cast<unsigned char>(line.back()))) line.pop_back();
    if (line.empty() || line == "...") return;
    ActorInfo who;
    bool found = false;
    auto* player = Player();
    if (!player) return;
    for (const auto& candidate : NearbyActors(2200.0f, 64)) {
        if (!candidate.ref || candidate.dead || !SamePlace(candidate.ref, player)) continue;
        if (labeled && candidate.name != speakerName) continue;
        if (!Talking(candidate.ref)) continue;
        if (found) return;
        who = candidate;
        found = true;
    }
    if (!found && !labeled && IsMenuOpenKind(MenuKind::Dialogue)) {
        auto* cross = CrosshairRef();
        found = cross && IsLivingActor(cross) && Describe(cross, who) && SamePlace(cross, player);
    }
    if (!found) return;
    if (labeled && g_sink.label) {
        const std::string display = g_sink.label(who);
        if (!display.empty() && display != speakerName)
            RelabelVanillaSubtitle(original, display + original.substr(colon));
    }
    const auto key = std::to_string(who.refId) + ":" + line;
    if (g_lastVanillaLine == key) return;
    g_lastVanillaLine = key;
    DialogMenuLine dm;
    dm.speakerRefId = who.refId;
    dm.speakerBaseId = who.baseId;
    dm.speakerName = speakerName.empty() ? who.name : speakerName;
    dm.prompt = "Dialogue";
    dm.response = line;
    if (g_sink.recordDialogue) g_sink.recordDialogue(dm);
    Log("Vanilla dialogue captured: %s: %.90s", dm.speakerName.c_str(), line.c_str());
}

void PollMenus() {
    PollVanillaDialogue();
    bool barterOpen = IsMenuOpenKind(MenuKind::Barter);
    if (barterOpen && !g_wasBarterOpen) {
        g_preMenuItems = SnapshotPlayerItems();
        if (g_lastActorName.empty()) g_lastActorName = ResolveNearestNpcName();
    } else if (!barterOpen && g_wasBarterOpen) {
        DiffContainerOrBarter(true);
    }
    g_wasBarterOpen = barterOpen;

    bool bookOpen = IsMenuOpenKind(MenuKind::Book);
    if (bookOpen && !g_wasBookOpen) {
        std::string title = g_lastBookName.empty() ? "a book" : ("'" + g_lastBookName + "'");
        Record(PlayerName() + " read " + title + " in " + CellName() + ".");
    }
    g_wasBookOpen = bookOpen;

    bool contOpen = IsMenuOpenKind(MenuKind::Container);
    if (contOpen && !g_wasContainerOpen) {
        g_preMenuItems = SnapshotPlayerItems();
    } else if (!contOpen && g_wasContainerOpen) {
        DiffContainerOrBarter(false);
    }
    g_wasContainerOpen = contOpen;

    std::string noteTitle = ActivePlayerNoteName();
    if (!noteTitle.empty() && noteTitle != g_lastNoteTitle) {
        g_lastNoteTitle = noteTitle;
        Record(PlayerName() + " read note '" + noteTitle + "' in " + CellName() + ".");
    } else if (noteTitle.empty()) {
        g_lastNoteTitle.clear();
    }
}

void PollEquipment() {
    TESObjectREFR* player = Player();
    if (!player) return;
    std::map<std::uint32_t, std::string> current;
    for (const InvItem& it : ActorItems(player)) {
        if (it.equipped) current[it.formId] = it.name;
    }
    if (g_equipPrimed) {
        std::string me = PlayerName();
        for (const auto& kv : current) {
            if (g_equippedIds.find(kv.first) == g_equippedIds.end()) Record(me + " equipped " + kv.second + ".");
        }
        for (const auto& kv : g_equippedIds) {
            if (current.find(kv.first) == current.end()) Record(me + " unequipped " + kv.second + ".");
        }
    }
    g_equippedIds = std::move(current);
    g_equipPrimed = true;
}

void PollCell() {
    const void* cell = PlayerCellPtr();
    if (!cell || cell == g_lastCell) return;
    std::string name = CellName();
    if (g_lastCell && name != g_lastCellName) {
        Record(PlayerName() + " traveled from " + (g_lastCellName.empty() ? "an unknown location" : g_lastCellName) + " to " + name + ".");
        if (g_sink.onCellChanged) g_sink.onCellChanged();
        if (g_sink.syncEnvironment) g_sink.syncEnvironment();
    }
    g_lastCell = cell;
    g_lastCellName = name;
    fights.clear();
    pendingLosses.clear();
    g_seenActors.clear();
}

void PollActors() {
    TESObjectREFR* player = Player();
    bool combat = InCombat(player);
    if (combat && !g_wasInCombat) Record(PlayerName() + " entered combat in " + CellName() + ".");
    g_wasInCombat = combat;
    const std::vector<ActorInfo> nearby = NearbyActors(3000.0f, 64);
    std::set<std::uint32_t> active;
    for (const auto& actor : nearby) {
        if (!actor.ref || actor.dead || !InCombat(actor.ref) || !SamePlace(actor.ref, player)) continue;
        active.insert(actor.refId);
        auto& state = fights[actor.refId];
        if (actor.health > 0) {
            if (state.last > actor.health + 1) state.hurtUntil = NowMs() + 6500;
            state.high = (std::max)(state.high, actor.health);
            state.last = actor.health;
        }
    }
    for (auto it = fights.begin(); it != fights.end();) {
        if (!active.count(it->first)) it = fights.erase(it);
        else ++it;
    }
    for (const ActorInfo& a : nearby) {
        auto it = g_seenActors.find(a.refId);
        bool alive = !a.dead;
        if (it != g_seenActors.end() && it->second.second && !alive) {
            Record(a.name + " died in " + CellName() + ".");
            if (a.ref && !a.creature && SamePlace(a.ref, player)) {
                float best = 1200.0f;
                std::uint32_t witness = 0;
                for (const auto& w : nearby) {
                    if (!w.ref || w.dead || w.creature || w.refId == a.refId ||
                        !SamePlace(w.ref, a.ref) || Sleeping(w.ref)) continue;
                    const bool party = a.teammate && w.teammate;
                    const bool faction = !a.primaryFaction.empty() && w.primaryFaction == a.primaryFaction;
                    const bool camp = a.name == w.name && (a.name == "Bandit" || a.name == "Forsworn");
                    if (!party && !faction && !camp) continue;
                    const float dist = ActorDistance(w.ref, a.ref);
                    if (dist >= 1200.0f || !HasLineOfSight(w.ref, a.ref)) continue;
                    if (auto f = fights.find(w.refId); f != fights.end()) {
                        ++f->second.witnessed;
                        f->second.fallen = a;
                        f->second.fallen.ref = nullptr;
                    }
                    if (dist >= best) continue;
                    best = dist;
                    witness = w.refId;
                }
                if (witness && pendingLosses.size() < 4) {
                    ActorInfo fallen = a;
                    fallen.ref = nullptr;
                    pendingLosses.push_back({fallen, witness, NowMs() + 20000});
                }
            }
        }
        g_seenActors[a.refId] = {a.name, alive};
    }
    if (g_seenActors.size() > 512) g_seenActors.clear();
    PollEquipment();
}

void PollQuests() {
    for (const QuestStage& q : RunningQuestStages()) {
        auto it = g_questStages.find(q.quest);
        if (g_questsPrimed && (it == g_questStages.end() || it->second != q.stage) && q.stage > 0 && !q.name.empty())
            Record("Quest Journal Updated: " + q.name + " (stage " + std::to_string(q.stage) + ")");
        g_questStages[q.quest] = q.stage;
    }
    g_questsPrimed = true;
}

void PollTime() {
    double h = GameHour();
    std::uint64_t now = NowMs();
    if (h <= 0.0) return;
    if (g_lastHour >= 0.0) {
        double advanced = h - g_lastHour;
        if (advanced < 0) advanced += 24.0;
        double realHours = static_cast<double>(now - g_lastHourAt) / 3600000.0;
        if (advanced >= 1.0 && realHours < 0.01) {
            int hours = static_cast<int>(std::lround(advanced));
            Record(PlayerName() + " rested for " + std::to_string(hours) + (hours == 1 ? " hour" : " hours") + " in " + CellName() + ".");
        }
    }
    g_lastHour = h;
    g_lastHourAt = now;
}

void PollActivate() {
    bool down = (GetAsyncKeyState(g_activateKey) & 0x8000) != 0;
    bool pressed = down && !g_activateDown;
    g_activateDown = down;
    if (!pressed) return;
    TESObjectREFR* ref = CrosshairRef();
    std::string name;
    std::string kind = RefKind(ref, name);
    if (name.empty()) return;
    std::string me = PlayerName();
    if (kind == "actor") {
        g_lastActorName = name;
    } else if (kind == "book" || kind == "note") {
        g_lastBookName = name;
        Record(me + " picked up " + name + " in " + CellName() + ".");
    } else if (kind == "item") {
        Record(me + " picked up " + name + " in " + CellName() + ".");
    } else if (kind == "container") {
        g_lastContainerName = name;
        g_lastContainerCorpse = false;
        Record(me + " searched " + name + ".");
    } else if (kind == "corpse") {
        g_lastContainerName = name;
        g_lastContainerCorpse = true;
        Record(me + " searched the corpse of " + name + ".");
    } else if (kind == "terminal") {
        Record(me + " used the terminal " + name + ".");
    }
}

}  // namespace

void WorldEventsInit(const WorldEventSink& sink) { g_sink = sink; }

void WorldEventsReset() {
    fights.clear();
    pendingLosses.clear();
    g_lastCell = nullptr;
    g_lastCellName.clear();
    g_seenActors.clear();
    g_questStages.clear();
    g_questsPrimed = false;
    g_lastHour = -1.0;
    g_wasInCombat = false;
    g_lastActorName.clear();
    g_lastContainerName.clear();
    g_lastContainerCorpse = false;
    g_lastBookName.clear();
    g_lastNoteTitle.clear();
    g_wasBarterOpen = false;
    g_wasBookOpen = false;
    g_wasContainerOpen = false;
    g_preMenuItems.clear();
    g_equippedIds.clear();
    g_equipPrimed = false;
    g_nextSync = NowMs() + 3000;
    g_nextPose = 0;
}

void WorldEventsTick(bool menuMode, bool gameFocused) {
    if (!Player()) return;
    std::uint64_t now = NowMs();
    try {
        if (now >= g_nextTimePoll) {
            g_nextTimePoll = now + 1000;
            PollTime();
        }
        PollMenus();
        if (menuMode) return;
        PollCell();
        if (gameFocused) PollActivate();
        if (now >= g_nextActorPoll) {
            g_nextActorPoll = now + 750;
            PollActors();
        }
        if (now >= g_nextQuestPoll) {
            g_nextQuestPoll = now + 3000;
            PollQuests();
        }
        if (now >= g_nextPose) {
            g_nextPose = now + 1000;
            if (g_sink.syncPose) {
                // Cover the exterior local-map footprint and include the
                // full current interior. Keep the event scan local.
                auto* player = Player();
                const auto radius = SameInteriorCell(player, player) ? 30000.0f : 18000.0f;
                const auto actors = NearbyActors(radius, 256);
                std::vector<ActorInfo> mapActors;
                mapActors.reserve(actors.size());
                std::set<std::uint32_t> seen;
                for (const ActorInfo& actor : actors) {
                    if (SamePlace(actor.ref, player) && seen.insert(actor.refId).second)
                        mapActors.push_back(actor);
                }
                g_sink.syncPose(mapActors);
            }
        }
        if (now >= g_nextSync) {
            g_nextSync = now + 10000;
            if (g_sink.syncEnvironment) g_sink.syncEnvironment();
        }
    } catch (...) {
        Log("World event poll faulted");
    }
}

}  // namespace sentai

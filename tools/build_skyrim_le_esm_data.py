"""Build Skyrim LE ESM lookup tables from ``decompiled/esm/`` into ``sentient_data/``.

Offline-only extractor: reads the static CSV exports in ``decompiled/esm/`` and writes
``esm_creatures.csv``, ``esm_qust.csv``, ``esm_perks.json``, ``esm_shouts.json``, and
``esm_crime_factions.json`` without touching any official Bethesda ESM or BSA file.
"""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path

GAME_ROOT = Path(__file__).resolve().parents[1]
ESM_DIR = GAME_ROOT / "decompiled" / "esm"
OUT_DIR = GAME_ROOT / "sentient_data"

_HUMANOID_RACE_PREFIXES = (
    "nordrace", "imperialrace", "bretonrace", "redguardrace",
    "darkelfrace", "highelfrace", "woodelfrace", "orcrace",
    "khajiitrace", "argonianrace", "elder", "manakinrace", "dremorarace",
    "snowelfrace", "afflictedrace", "defaultrace",
)

_SKILL_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("One-Handed", ("armsman", "bladesman", "bonebreaker", "dualfurry", "dualfury", "dualsavagery", "fightingstance", "criticalcharge", "savagestrike", "paralyzingstrike", "hackandslash", "onehanded")),
    ("Two-Handed", ("barbarian", "championsstance", "devastatingblow", "greatsword", "skullcrusher", "limbsplitter", "deepwounds", "sweep", "warmaster", "twohanded")),
    ("Archery", ("overdraw", "eagleeye", "steadyhand", "powershot", "quickshot", "hunter", "rangermove", "bullseye", "marksman", "archery")),
    ("Block", ("shieldwall", "deflectarrows", "elementalprotection", "blockrunner", "powerbash", "deadlybash", "disarmingbash", "shieldcharge", "quickreflexes", "block")),
    ("Smithing", ("steel", "dwarven", "elven", "orcish", "ebony", "daedric", "dragonarmor", "arcane", "glass", "advancedarmors", "smithing")),
    ("Heavy Armor", ("juggernaut", "fists", "cushioned", "conditioning", "wellfitted", "towerofstrength", "matchingset", "reflectblows", "heavyarmor")),
    ("Light Armor", ("agiledefender", "customfit", "unhindered", "windwalker", "deftmovement", "lightarmor")),
    ("Pickpocket", ("lightfingers", "nightthief", "poisoned", "cutpurse", "extrapockets", "keymaster", "misdirection", "perfecttouch", "pickpocket")),
    ("Lockpicking", ("novicelocks", "apprenticelocks", "adeptlocks", "expertlocks", "masterlocks", "quickhands", "waxkey", "golden", "treasurehunter", "lockbreaker", "unbreakable", "lockpicking")),
    ("Sneak", ("stealth", "backstab", "deadlyaim", "assassinsblade", "muffledmovement", "lightfoot", "silentroll", "silence", "shadowwarrior", "sneak")),
    ("Alchemy", ("alchemist", "physician", "benefactor", "poisoner", "experimenter", "concentratedpoison", "greenthumb", "snakeblood", "purity", "alchemy")),
    ("Speech", ("haggling", "allure", "merchant", "investor", "fence", "mastertrader", "bribery", "persuasion", "intimidation", "speech")),
    ("Alteration", ("alteration", "magearmor", "magicresistance", "stability", "atronach")),
    ("Conjuration", ("conjuration", "summoner", "atromancy", "necromancy", "darksouls", "mysticbinding", "soulstealer", "oblivionbinding", "twinsouls")),
    ("Destruction", ("destruction", "augmentedflames", "augmentedfrost", "augmentedshock", "intenseflames", "deepfreeze", "disintegrate", "impact", "runemaster")),
    ("Illusion", ("illusion", "anamage", "kindredmage", "quietcasting", "masterofthemind", "hypnoticgaze", "aspectofterror", "rage")),
    ("Restoration", ("restoration", "regeneration", "necromage", "respite", "wardabsorb", "recovery", "avoiddeath")),
    ("Enchanting", ("enchanter", "fireenchanter", "frostenchanter", "stormenchanter", "insightfulenchanter", "corpusenchanter", "extraeffect", "soulsqueezer", "soulsiphon", "enchant")),
]


def _is_creature_row(row: dict[str, str]) -> bool:
    race = (row.get("race") or "").strip().lower()
    vt = (row.get("voice_type") or "").strip()
    cls = (row.get("class") or "").strip().lower()
    if vt.startswith("Cr"):
        return True
    if "animal" in cls or "creature" in cls or "predator" in cls or "dragon" in cls:
        return True
    if not race:
        return False
    if any(race.startswith(p) for p in _HUMANOID_RACE_PREFIXES):
        return False
    if "child" in race:
        return False
    return True


def _infer_perk_skill(edid: str, name: str) -> str:
    probe = re.sub(r"[^a-z0-9]", "", f"{edid} {name}".lower())
    if "vampire" in probe or edid.lower().startswith("dlc1vampire"):
        return "Vampire Lord"
    if "werewolf" in probe or "lycan" in probe:
        return "Werewolf"
    for skill, words in _SKILL_KEYWORDS:
        if any(w in probe for w in words):
            return skill
    return "Special"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Creatures (from npc.csv)
    creatures: list[dict[str, str]] = []
    seen_creatures: set[str] = set()
    with open(ESM_DIR / "npc.csv", encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh):
            if not _is_creature_row(row):
                continue
            edid = (row.get("edid") or "").strip()
            name = (row.get("name") or "").strip()
            fid = (row.get("formid") or "").strip().upper()
            if not name or not edid or edid.lower() in seen_creatures:
                continue
            seen_creatures.add(edid.lower())
            creatures.append({
                "source_esm": (row.get("file") or "Skyrim.esm").strip(),
                "creature_id": edid,
                "form_id": fid,
                "name": name,
                "race": (row.get("race") or "").strip(),
                "voice_type": (row.get("voice_type") or "").strip(),
            })

    with open(OUT_DIR / "esm_creatures.csv", "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=["source_esm", "creature_id", "name", "level", "health", "gold", "script_id", "form_id", "race", "voice_type"],
        )
        writer.writeheader()
        for c in creatures:
            writer.writerow({
                "source_esm": c["source_esm"],
                "creature_id": c["creature_id"],
                "name": c["name"],
                "level": "",
                "health": "",
                "gold": "",
                "script_id": "",
                "form_id": c["form_id"],
                "race": c["race"],
                "voice_type": c["voice_type"],
            })

    # 2. Quests (from quests.csv)
    quests: list[dict[str, str]] = []
    with open(ESM_DIR / "quests.csv", encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh):
            fid = (row.get("formid") or "").strip().upper()
            edid = (row.get("edid") or "").strip()
            name = (row.get("name") or "").strip()
            plugin = (row.get("file") or "Skyrim.esm").strip()
            if not fid or not (name or edid):
                continue
            quests.append({
                "form_id": fid,
                "editor_id": edid,
                "name": name or edid,
                "plugin": plugin,
            })

    with open(OUT_DIR / "esm_qust.csv", "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["form_id", "editor_id", "name", "plugin"])
        writer.writeheader()
        writer.writerows(quests)

    # 3. Perks & Shouts (from records.csv)
    perks: list[dict[str, str]] = []
    shouts: list[dict[str, str]] = []
    words_of_power: list[dict[str, str]] = []
    with open(ESM_DIR / "records.csv", encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh):
            rtype = (row.get("type") or "").strip()
            if rtype not in ("PERK", "SHOU", "WOOP"):
                continue
            fid = (row.get("formid") or "").strip().upper()
            edid = (row.get("edid") or "").strip()
            name = (row.get("name") or "").strip()
            plugin = (row.get("file") or "Skyrim.esm").strip()
            if not fid or not name:
                continue
            low_ed = edid.lower()
            if rtype == "PERK":
                if any(skip in low_ed for skip in ("cr", "dun", "alduin", "temp", "test", "npc", "enc", "trap", "perkghost", "fx")):
                    if not any(keep in low_ed for keep in ("dlc1vampire", "werewolf", "dragonborn", "sailor", "agent", "ancientknowledge", "sinderion", "archmage")):
                        continue
                perks.append({
                    "form_id": fid,
                    "editor_id": edid,
                    "name": name,
                    "skill": _infer_perk_skill(edid, name),
                    "plugin": plugin,
                })
            elif rtype == "SHOU":
                if any(skip in low_ed for skip in ("cr", "alduin", "draugr", "greybeard", "miraak", "centurion", "test", "dun")):
                    continue
                shouts.append({
                    "form_id": fid,
                    "editor_id": edid,
                    "name": name,
                    "plugin": plugin,
                })
            elif rtype == "WOOP":
                words_of_power.append({
                    "form_id": fid,
                    "editor_id": edid,
                    "name": name,
                    "plugin": plugin,
                })

    (OUT_DIR / "esm_perks.json").write_text(
        json.dumps({"count": len(perks), "perks": perks}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (OUT_DIR / "esm_shouts.json").write_text(
        json.dumps({"count": len(shouts), "shouts": shouts, "words": words_of_power}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # 4. Hold & Regional Crime Factions
    crime_factions = [
        {"local_id": "0267EA", "plugin": "Skyrim.esm", "editor_id": "CrimeFactionWhiterun", "hold": "Whiterun", "capital": "Whiterun", "banner": "banner/whiterun"},
        {"local_id": "029DB0", "plugin": "Skyrim.esm", "editor_id": "CrimeFactionHaafingar", "hold": "Haafingar", "capital": "Solitude", "banner": "banner/solitude"},
        {"local_id": "0267E3", "plugin": "Skyrim.esm", "editor_id": "CrimeFactionEastmarch", "hold": "Eastmarch", "capital": "Windhelm", "banner": "banner/windhelm"},
        {"local_id": "02816B", "plugin": "Skyrim.esm", "editor_id": "CrimeFactionRift", "hold": "The Rift", "capital": "Riften", "banner": "banner/riften"},
        {"local_id": "02816C", "plugin": "Skyrim.esm", "editor_id": "CrimeFactionReach", "hold": "The Reach", "capital": "Markarth", "banner": "banner/markarth"},
        {"local_id": "028170", "plugin": "Skyrim.esm", "editor_id": "CrimeFactionFalkreath", "hold": "Falkreath", "capital": "Falkreath", "banner": "banner/falkreath"},
        {"local_id": "02816E", "plugin": "Skyrim.esm", "editor_id": "CrimeFactionPale", "hold": "The Pale", "capital": "Dawnstar", "banner": "banner/dawnstar"},
        {"local_id": "02816D", "plugin": "Skyrim.esm", "editor_id": "CrimeFactionHjaalmarch", "hold": "Hjaalmarch", "capital": "Morthal", "banner": "banner/hjaalmarch"},
        {"local_id": "02816F", "plugin": "Skyrim.esm", "editor_id": "CrimeFactionWinterhold", "hold": "Winterhold", "capital": "Winterhold", "banner": "banner/winterhold"},
        {"local_id": "018279", "plugin": "Dragonborn.esm", "editor_id": "DLC2CrimeRavenRockFaction", "hold": "Solstheim", "capital": "Raven Rock", "banner": "banner/solstheim"},
    ]
    (OUT_DIR / "esm_crime_factions.json").write_text(
        json.dumps({"count": len(crime_factions), "holds": crime_factions}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    print(
        f"Extracted {len(creatures)} creatures, {len(quests)} quests, "
        f"{len(perks)} perks, {len(shouts)} shouts ({len(words_of_power)} words), "
        f"{len(crime_factions)} hold crime factions."
    )


if __name__ == "__main__":
    main()

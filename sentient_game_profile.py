"""Shared game-profile resolver for Sentient Creation Engine ports (Skyrim LE, Skyrim SE, Fallout 4).

All non-game-specific Python modules (main.py, sentient_core, voice_core, game_ipc,
game_memory, prompt_generator, voice_adapter, creation_lip) are byte-for-byte identical
across Skyrim LE, Skyrim SE, and Fallout 4, reading paths and lore labels from PROFILE.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path


@dataclass(frozen=True)
class SentientGameProfile:
    game_id: str
    display_name: str
    universe: str  # "tes" or "fallout"
    engine_tag: str  # "skse", "skse64", "f4se"
    xse_folder: str  # "SKSE" or "F4SE"
    plugin_dll: str
    loader_exe: str
    game_exe: str
    game_process: str
    ready_contract: str
    supervisor_mutex: str
    mo2_instance: str
    master_esm: str
    esp_form_version: int
    esp_hedr_version: float
    lip_tracks: int
    lip_morphs: int
    voice_prefix: str
    db_filename: str
    currency_singular: str
    currency_plural: str
    currency_edid: str
    default_race: str
    default_class: str
    default_region: str
    default_town: str
    chronicler_title: str
    stranger_noun: str
    prompt_game_name: str
    prompt_realm: str
    prompt_era: str
    prompt_voice: str
    prompt_creature_voice: str


PROFILES: dict[str, SentientGameProfile] = {
    "skyrim_le": SentientGameProfile(
        game_id="skyrim_le",
        display_name="Sentient Skyrim LE",
        universe="tes",
        engine_tag="skse",
        xse_folder="SKSE",
        plugin_dll="SkyrimLEAIChat.dll",
        loader_exe="skse_loader.exe",
        game_exe="TESV.exe",
        game_process="TESV",
        ready_contract="sentient_skyrim_le.daemon_ready.v1",
        supervisor_mutex="SentientSkyrimLESupervisor",
        mo2_instance="Skyrim",
        master_esm="Skyrim.esm",
        esp_form_version=43,
        esp_hedr_version=1.70,
        lip_tracks=33,
        lip_morphs=16,
        voice_prefix="skyrim",
        db_filename="sentient_world.db",
        currency_singular="septim",
        currency_plural="septims",
        currency_edid="Gold001",
        default_race="Nord",
        default_class="Adventurer",
        default_region="Skyrim",
        default_town="Whiterun",
        chronicler_title="The Skyrim Chronicler",
        stranger_noun="traveler",
        prompt_game_name="Skyrim",
        prompt_realm="Tamriel, especially Skyrim",
        prompt_era="the Fourth Era, around 4E 201",
        prompt_voice="grounded Nordic-fantasy speech shaped by holds, local custom, gods, magic, weather, craft, and personal honor",
        prompt_creature_voice="distinct creature voices shaped by instinct, ancient memory, territory, hunger, or magic; dragons, draugr, atronachs, trolls, and beasts must not sound like generic wasteland monsters",
    ),
    "skyrim_se": SentientGameProfile(
        game_id="skyrim_se",
        display_name="Sentient Skyrim SE",
        universe="tes",
        engine_tag="skse64",
        xse_folder="SKSE",
        plugin_dll="SkyrimSEAIChat.dll",
        loader_exe="skse64_loader.exe",
        game_exe="SkyrimSE.exe",
        game_process="SkyrimSE",
        ready_contract="sentient_skyrim_se.daemon_ready.v1",
        supervisor_mutex="SentientSkyrimSESupervisor",
        mo2_instance="Skyrim Special Edition Ultimate",
        master_esm="Skyrim.esm",
        esp_form_version=44,
        esp_hedr_version=1.71,
        lip_tracks=33,
        lip_morphs=16,
        voice_prefix="skyrim",
        db_filename="sentient_world.db",
        currency_singular="septim",
        currency_plural="septims",
        currency_edid="Gold001",
        default_race="Nord",
        default_class="Adventurer",
        default_region="Skyrim",
        default_town="Whiterun",
        chronicler_title="The Skyrim Chronicler",
        stranger_noun="traveler",
        prompt_game_name="Skyrim",
        prompt_realm="Tamriel, especially Skyrim",
        prompt_era="the Fourth Era, around 4E 201",
        prompt_voice="grounded Nordic-fantasy speech shaped by holds, local custom, gods, magic, weather, craft, and personal honor",
        prompt_creature_voice="distinct creature voices shaped by instinct, ancient memory, territory, hunger, or magic; dragons, draugr, atronachs, trolls, and beasts must not sound like generic wasteland monsters",
    ),
    "fallout4": SentientGameProfile(
        game_id="fallout4",
        display_name="Sentient Fallout 4",
        universe="fallout",
        engine_tag="f4se",
        xse_folder="F4SE",
        plugin_dll="Fallout4AIChat.dll",
        loader_exe="f4se_loader.exe",
        game_exe="Fallout4.exe",
        game_process="Fallout4",
        ready_contract="sentient_fallout4.daemon_ready.v1",
        supervisor_mutex="SentientFallout4Supervisor",
        mo2_instance="Fallout 4 Ultimate!",
        master_esm="Fallout4.esm",
        esp_form_version=131,
        esp_hedr_version=1.00,
        lip_tracks=60,
        lip_morphs=43,
        voice_prefix="fo4",
        db_filename="sentient_world.db",
        currency_singular="cap",
        currency_plural="caps",
        currency_edid="Caps001",
        default_race="Human",
        default_class="Survivor",
        default_region="the Commonwealth",
        default_town="Diamond City",
        chronicler_title="The Commonwealth Chronicler",
        stranger_noun="wanderer",
        prompt_game_name="Fallout 4",
        prompt_realm="the Commonwealth",
        prompt_era="the year 2287, 210 years after the Great War",
        prompt_voice="grounded post-apocalyptic speech shaped by settlement life, scarcity, radiation, technology, factions, and pre-war memory",
        prompt_creature_voice="distinct creature voices shaped by instinct, damaged memory, programming, territory, hunger, or mutation; feral ghouls, super mutants, robots, mole rats, and deathclaws must not sound like generic fantasy monsters",
    ),
}


def detect_profile(root: Path | None = None) -> SentientGameProfile:
    forced = os.environ.get("SENTIENT_GAME_ID", "").strip().lower()
    if forced in PROFILES:
        return PROFILES[forced]
    base = Path(root or Path(__file__).resolve().parent)
    if (base / "Fallout4.exe").exists() or base.name.lower() == "fallout 4":
        return PROFILES["fallout4"]
    if (base / "SkyrimSE.exe").exists() or "special edition" in base.name.lower():
        return PROFILES["skyrim_se"]
    if (base / "TESV.exe").exists() or base.name.lower() == "skyrim":
        return PROFILES["skyrim_le"]
    return PROFILES["skyrim_se"]


PROFILE: SentientGameProfile = detect_profile()

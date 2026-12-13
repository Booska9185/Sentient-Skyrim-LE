"""Player-facing gameplay switches shared by the daemon, the Web Control Panel and SkyrimLEAIChat.dll.

Ported from Sentient Morrowind 4.2 / Sentient Vegas 1.1.0 for Skyrim LE (microphone-only).
Every switch lives in ``.env`` (editable from the Web Control Panel). The daemon reads them live
on each request; the SKSE plugin live-reloads ``Data\\SKSE\\Plugins\\Sentient\\config\\gameplay.json``,
refreshed when the daemon starts and whenever settings are saved from the panel.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from . import name_generator
from .settings import ENV_FILE, read_setting

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}

GAMEPLAY_SETTINGS: dict[str, dict[str, Any]] = {
    "MIC_START_ON": {
        "default": "false",
        "kind": "bool",
        "label": "Start with microphone listening",
        "help": "Leave off to start Skyrim with the mic idle. Press F7 to toggle listening during play.",
    },
    "MIC_TARGET_MODE": {
        "default": "open",
        "kind": "choice",
        "options": ["open", "look"],
        "label": "Microphone: who hears you",
        "help": "open = keep talking to your current partner (or say someone's name aloud to address them). "
                "look = whoever is under your crosshair when you speak becomes your partner.",
    },
    "MIC_READY_ICON": {
        "default": "true",
        "kind": "bool",
        "label": "Mic-ready HUD notice",
        "help": "Show a clear 'Listening... speak now' HUD notice when your voice is being recorded.",
    },
    "SHOW_ACTIVE_NPC_NAME": {
        "default": "true",
        "kind": "bool",
        "label": "Show generated NPC names on crosshair",
        "help": "Show the lore name of generic guards, bandits, and travelers when you look at them.",
    },
    "GENERATED_NAMES_ENABLED": {
        "default": "true",
        "kind": "bool",
        "label": "Generated NPC names",
        "help": "Give generic Hold guards, bandits, soldiers, hunters, and townsfolk unique Elder Scrolls names. "
                "Turn off to keep vanilla titles (e.g. 'Whiterun Guard').",
    },
    "CREATURE_SPEECH": {
        "default": "all",
        "kind": "choice",
        "options": ["all", "sentient", "none"],
        "label": "Creature speech",
        "help": "all = every creature has sentience and speaks (including wildlife like skeevers, wolves, and mudcrabs). "
                "sentient = only Dragons, Giants, Rieklings, Falmer, Hagravens, Spriggans, Daedra, and talking canon "
                "companions (Barbas) speak. none = turn creature speech off.",
    },
    "VOICE_SPEED": {
        "default": "1.12",
        "kind": "choice",
        "options": ["0.9", "1.0", "1.05", "1.12", "1.18", "1.25", "1.35"],
        "label": "Voice speed",
        "help": "How fast NPCs speak. 1.12 is natural Skyrim pacing; 1.0 matches slower theatrical reads.",
    },
    "AI_REPLY_LANGUAGE": {
        "default": "English",
        "kind": "text",
        "label": "Language NPCs speak",
        "help": "The language NPCs answer in, e.g. English, German, French, Spanish, Polish, Russian.",
    },
}

ENGINE_CONFIG_FILENAME = "gameplay.json"


def _env_path(env_path: Union[str, Path, None]) -> Path:
    return Path(env_path) if env_path else ENV_FILE


def _raw(key: str, env_path: Union[str, Path, None]) -> Optional[str]:
    return read_setting(key, env_path=_env_path(env_path))


def get(key: str, *, env_path: Union[str, Path, None] = None) -> str:
    """Current value of a gameplay switch, falling back to its default when unset or invalid."""
    meta = GAMEPLAY_SETTINGS[key]
    default = str(meta["default"])
    raw = _raw(key, env_path)
    if raw is None or not str(raw).strip():
        return default
    value = str(raw).strip()
    kind = meta["kind"]
    if kind == "bool":
        low = value.lower()
        if low in _TRUE_VALUES:
            return "true"
        if low in _FALSE_VALUES:
            return "false"
        return default
    if kind == "choice":
        options = [str(o) for o in meta.get("options", [])]
        return value if value in options else (value.lower() if value.lower() in options else default)
    return value


def is_on(key: str, *, env_path: Union[str, Path, None] = None) -> bool:
    return get(key, env_path=env_path) == "true"


def all_values(*, env_path: Union[str, Path, None] = None) -> dict[str, str]:
    return {key: get(key, env_path=env_path) for key in GAMEPLAY_SETTINGS}


def engine_config(*, env_path: Union[str, Path, None] = None) -> dict[str, Any]:
    """The subset of switches SkyrimLEAIChat.dll reads from config/gameplay.json."""
    return {
        "mic_target_mode": get("MIC_TARGET_MODE", env_path=env_path),
        "mic_ready_icon": is_on("MIC_READY_ICON", env_path=env_path),
        "show_active_npc_name": is_on("SHOW_ACTIVE_NPC_NAME", env_path=env_path),
        "generated_names_enabled": is_on("GENERATED_NAMES_ENABLED", env_path=env_path),
        "creature_speech": get("CREATURE_SPEECH", env_path=env_path),
        # Keep the recognition service available for F7 without starting capture.
        "mic_enabled": is_on("MIC_START_ON", env_path=env_path) and
                       str(_raw("MIC_ENABLED", env_path) or "true").strip().lower() not in _FALSE_VALUES,
    }


def write_engine_config(config_dir: Union[str, Path], *, env_path: Union[str, Path, None] = None) -> Path:
    target_dir = Path(config_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / ENGINE_CONFIG_FILENAME
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(engine_config(env_path=env_path), indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)
    return target


# ── Skyrim Creature Speech ────────────────────────────────────────────────────────────────────────────
_SENTIENT_SKYRIM_CREATURES = (
    "dragon", "alduin", "paarthurnax", "odahviing", "durnehviir",
    "giant", "riekling", "falmer", "hagraven", "spriggan",
    "dremora", "daedra", "atronach", "seeker", "lurker",
    "vampire lord", "gargoyle", "wispmother", "dragon priest",
)
_TALKING_CANON_CREATURES = {"paarthurnax", "alduin", "odahviing", "durnehviir", "barbas", "hermaeus mora", "hircine"}
_NON_SPEAKING_BEASTS = (
    "wolf", "mudcrab", "skeever", "spider", "bear", "sabre cat", "sabrecat",
    "chaurus", "deer", "elk", "fox", "goat", "cow", "chicken", "hare", "rabbit",
    "horse", "mammoth", "horker", "slaughterfish", "netch", "ash hopper",
    "ice wraith", "skeleton", "draugr", "dwarven spider", "dwarven sphere",
)


def _is_creature(entity_type: str) -> bool:
    return "creature" in str(entity_type or "").strip().lower()


def creature_can_talk(
    *,
    entity_type: str = "NPC",
    record_id: str = "",
    name: str = "",
    creature_type: str = "",
    race: str = "",
    mode: Optional[str] = None,
    env_path: Union[str, Path, None] = None,
) -> bool:
    """Whether an actor may speak under the CREATURE_SPEECH setting. NPCs always may."""
    if not _is_creature(entity_type):
        return True
    mode = (mode or get("CREATURE_SPEECH", env_path=env_path)).lower()
    if mode == "all":
        return True
    if mode == "none":
        return False
    clean_name = name_generator.strip_instance_number(str(name or "")).strip().lower()
    base = clean_name.split("(", 1)[0].strip()
    probe = f"{clean_name} {str(race or '').lower()} {str(record_id or '').split('#', 1)[0].lower()} {str(creature_type or '').lower()}"
    if base in _TALKING_CANON_CREATURES or name_generator.is_unique_canon_creature(base):
        return True
    if any(word in probe for word in _SENTIENT_SKYRIM_CREATURES):
        return True
    if any(word in probe for word in _NON_SPEAKING_BEASTS):
        return False
    category = name_generator.classify_creature_category(probe, creature_type)
    return category in ("dragon", "daedra")


def filter_speaking_actors(actors: Any, *, env_path: Union[str, Path, None] = None) -> list:
    """Drop creatures that may not talk from a list of actor dicts."""
    mode = get("CREATURE_SPEECH", env_path=env_path)
    if not isinstance(actors, list):
        return []
    if mode == "all":
        return list(actors)
    kept = []
    for actor in actors:
        if not isinstance(actor, Mapping):
            continue
        stats = actor.get("stats") if isinstance(actor.get("stats"), Mapping) else {}
        entity_type = str(
            actor.get("entity_type") or actor.get("entityType") or actor.get("type")
            or stats.get("entity_type") or "NPC"
        )
        if creature_can_talk(
            entity_type=entity_type,
            record_id=str(actor.get("id") or actor.get("record_id") or ""),
            name=str(actor.get("name") or ""),
            creature_type=str(actor.get("creature_type") or stats.get("creature_type") or ""),
            race=str(actor.get("race") or ""),
            mode=mode,
            env_path=env_path,
        ):
            kept.append(actor)
    return kept


def voice_speed(*, env_path: Union[str, Path, None] = None) -> float:
    try:
        return min(max(float(get("VOICE_SPEED", env_path=env_path)), 0.5), 2.0)
    except ValueError:
        return float(GAMEPLAY_SETTINGS["VOICE_SPEED"]["default"])


_XTTS_LANGUAGES = {
    "english": "en", "spanish": "es", "french": "fr", "german": "de", "italian": "it", "portuguese": "pt",
    "polish": "pl", "turkish": "tr", "russian": "ru", "dutch": "nl", "czech": "cs", "arabic": "ar",
    "chinese": "zh-cn", "japanese": "ja", "hungarian": "hu", "korean": "ko", "hindi": "hi",
}


def reply_language(*, env_path: Union[str, Path, None] = None) -> str:
    return get("AI_REPLY_LANGUAGE", env_path=env_path).strip() or "English"


def is_english(*, env_path: Union[str, Path, None] = None) -> bool:
    return reply_language(env_path=env_path).strip().lower() in {"english", "en", "en-us", "en-gb"}


def xtts_language(*, env_path: Union[str, Path, None] = None) -> Optional[str]:
    lang = reply_language(env_path=env_path).strip().lower()
    if lang in _XTTS_LANGUAGES.values():
        return lang
    return _XTTS_LANGUAGES.get(lang)


def language_instruction(*, env_path: Union[str, Path, None] = None) -> str:
    if is_english(env_path=env_path):
        return ""
    lang = reply_language(env_path=env_path)
    return (
        f"\n\nLANGUAGE: Write every spoken line, reply and description in {lang}. Keep character names, "
        f"place names, and any required tags, labels or format keywords (such as [GIVE_ITEM: ...], "
        f"RESPONDING_NPC:, NONE, or JSON keys) exactly as instructed, untranslated."
    )

import os
import sys
_home=os.path.dirname(os.path.abspath(__file__))
os.environ["SENTIENT_HOME"]=_home
os.environ["SENTIENT_GAME"]='skyrimle'
os.environ["SENTIENT_GAME_ROOT"]=_home
if _home not in sys.path:sys.path.insert(0,_home)
import json
import sqlite3
import shutil
import prompt_generator
import voice_adapter as sentient_voice
import socket
import re
import hashlib
import urllib.request
import urllib.error
import threading
import time
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

# â”€â”€ Modular sub-systems â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
from sentient_game_profile import PROFILE
from game_lore import LORE
import game_memory
import game_ipc
from fallout3_adapters.normalization import normalize_observation
from sentient_core import lore_check
from sentient_core import actions, console, dialogue_context, dm_director, llm_client
from sentient_core import heard_memory

# --- npc-engine: Sentient NPC Engine hooks (stamped by "Sentient NPC Engine/stamp.py"; see sentient_core/npc_mind.py) ---
from sentient_core import npc_mind as _npc_mind
_npc_mind.configure("skyrimle", os.environ["SENTIENT_HOME"], os.environ["SENTIENT_GAME_ROOT"], "sentient_core")
from sentient_core import presence as _presence

# --- world-engine: Sentient World Engine hooks (stamped by "Sentient World Engine/stamp_world.py") ---
from sentient_core import world_adapter as _world


def _field_or_missing(value, field, where):
    """A player/actor field as the game sent it. A missing one is logged and left empty, never invented."""
    out = str(value or "").strip()
    if not out:
        print(f"[{field.upper()} MISSING] {where}: the game sent no {field}; none was invented")
    return out


def _race_or_missing(value, where):
    """The race the game sent. A missing race is logged and left empty, never replaced with a default."""
    race = str(value or "").strip()
    if not race:
        print(f"[RACE MISSING] {where}: the game sent no race; none was invented")
    return race


def _world_call(where, fn, *args, **kwargs):
    """A hook that only feeds the world: a failure is logged with its traceback and the request goes on."""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        _world.we.log_error(where, exc)
        return None


def _world_start():
    _world.start("skyrimle", os.environ["SENTIENT_GAME_ROOT"], world_dir=get_world_dir, log=print, data_dir=os.path.join(os.environ["SENTIENT_HOME"], "npc_mind_data"))


# A group continuation is private to its exact world, location and actor instances.
# Unscoped legacy Listen_Session is never read as an NPC/DM prompt.
_listen_scene_cache = {}


def _listen_scene_key(world_id, active_cell, participants):
    ids = tuple(sorted(str(p.get("instance_id") or p.get("id") or "").strip().casefold()
                       for p in participants))
    cell = str(active_cell or "").strip().casefold()
    if not world_id or not cell or not ids or not all(ids) or len(set(ids)) != len(ids):
        return None
    return str(world_id), cell, ids


def _read_listen_scene(world_id, active_cell, participants, continue_scene):
    key = _listen_scene_key(world_id, active_cell, participants)
    if not key or not continue_scene:
        return {"short_term": []}
    return {"short_term": [dict(row) for row in _listen_scene_cache.get(key, [])]}


def _write_listen_scene(world_id, active_cell, participants, memory):
    key = _listen_scene_key(world_id, active_cell, participants)
    if key:
        # Only store actually emitted dialogue, not earlier director prompts
        # or private per-turn notes embedded inside their user messages.
        _listen_scene_cache[key] = [{"role": "model", "text": str(row.get("text") or "")}
                                    for row in (memory.get("short_term") or [])[-12:]
                                    if isinstance(row, dict) and row.get("role") == "model"]
        if len(_listen_scene_cache) > 64:
            _listen_scene_cache.pop(next(iter(_listen_scene_cache)), None)


def _reaction_candidate(nearby_candidates, listener, speech_text):
    # Decide who answers before retrieving private memories. Name matching must
    # never pick the first of several same-named actors by accident.
    cast = [c for c in nearby_candidates if c.get("id") and str(c["id"]).casefold() != "player"]
    named = []
    for c in cast:
        if not c.get("addressable"):
            continue
        first = re.split(r"[\s(]", str(c.get("name") or "").strip(), maxsplit=1)[0]
        if len(first) >= 3 and re.search(rf"\b{re.escape(first)}\b", speech_text or "", re.IGNORECASE):
            named.append(c)
    if len(named) == 1:
        return named[0]
    if listener:
        return resolve_roster_speaker(listener.get("id"), cast)
    return cast[0] if cast and not named else None


def _world_scene_history(listen_mem, is_continue):
    if not is_continue:
        return []
    return [ln for t in (listen_mem.get("short_term") or []) if isinstance(t, dict) and t.get("role") == "model"
            for ln in str(t.get("text") or "").splitlines() if ln.strip()][-6:]


def _plan_participant(label, participants, by_key):
    """A planned speaker still needs a unique current actor instance."""
    return resolve_roster_speaker(label, participants)


def _world_listen_plan(world_id, participants, request_data, perception, n_lines, player_text, is_continue, place,
                       choice=None, direction=(), story=None):
    """The world's plan for this group, as the AI DM directed it (choice, direction, story). Raises on failure: the
    scene then fails visibly."""
    return _world.plan_listen(world_id, participants, request_data, (perception or {}).get("presence") or "", n_lines,
                              player_text=player_text, is_continue=is_continue, place=place,
                              quotes=() if choice is not None else _world.quotes_for(world_id, participants, place),
                              choice=choice, direction=direction, story=story)


def _world_bark_speaker(display_name, raw_npc_id, target_data, creature):
    speaker = {**(target_data if isinstance(target_data, dict) else {}), "name": display_name,
               "raw_id": str(raw_npc_id or "").split("#", 1)[0]}
    if creature:
        speaker["type"] = "Creature"
    return speaker


def _world_bark_plan(world_id, display_name, raw_npc_id, target_data, request_data, private, place, creature,
                     choice=None, angle=""):
    return _world.plan_bark(world_id, _world_bark_speaker(display_name, raw_npc_id, target_data, creature), request_data,
                            "hidden" if private else "near", place=place, choice=choice, angle=angle)
# --- end world-engine ---


def _presence_listen(perception, participants, request_data):
    """Smart presence radius: face to face, nearby or hidden decides how a group's talk treats the player."""
    out = _presence.apply_listen(perception, participants, request_data)
    print(f"[SENTIENT PRESENCE] listen scene: player {out.get('presence', '?')} (~{out.get('min_distance')} units)")
    return out


def _npc_mind_bind(api_key, model_name):
    """The engine's background writing and one-line fixes use the player's own provider and model."""
    m = _npc_mind.mind()
    if m is not None:
        m.bind_llm(lambda system, history, n: call_gemini_api(api_key, model_name, system, history, max_tokens=n))


def _npc_mind_review(speaker, sentence, player_text):
    m = _npc_mind.mind()
    if m is None:
        return sentence
    return _npc_mind.safe(m.review_sentence, speaker.npc_id, speaker.name, sentence, player_text, speaker.is_creature,
                          default=sentence)


def _npc_mind_finish(speaker, reply, streamed, player_text):
    m = _npc_mind.mind()
    if m is None or not reply:
        return reply
    texts = [str(item.get("text", "")) for item in streamed] if streamed is not None else None
    return _npc_mind.safe(m.finish_reply, speaker.npc_id, speaker.name, reply, texts, player_text, speaker.is_creature,
                          default=reply)


def _npc_mind_deflect(speaker):
    m = _npc_mind.mind()
    fallback = "Let's talk about something else."
    return _npc_mind.safe(m.deflection, speaker.npc_id, speaker.name, default=fallback) if m else fallback


def _npc_mind_llm_default():
    """The DM page can be used before anyone has talked: bind the player's own configured model from .env."""
    try:
        api_key, model_name, _fallback, _light = parse_env()
    except Exception:
        return
    if model_name:
        _npc_mind_bind(api_key, model_name)


_npc_mind.set_llm_fallback(_npc_mind_llm_default)


def _npc_mind_world(command, world_id, parent_world_id, request_data):
    """Each save keeps its own NPC-engine state (gossip, DM notes, who lives with you, what NPCs make of you),
    frozen and restored together with the game's own memories."""
    m = _npc_mind.mind()
    if m is None:
        return
    try:
        if command in ("save_game", "save_checkpoint", "quicksave"):
            new = request_data.get("new_session_id")
            new = sanitize_world_id(new) if new else ""
            m.save_game(world_id, new if new != world_id else "")
        elif command == "fork":
            m.fork_save(sanitize_world_id(request_data.get("old_world_id", "default")),
                        sanitize_world_id(request_data.get("new_world_id") or ""))
        elif request_data.get("world_id"):
            m.set_save(world_id, sanitize_world_id(parent_world_id) if parent_world_id else "",
                       command in ("load_game", "quickload"))
    except Exception as e:
        print(f"[NPC ENGINE] per-save state: {e}")
# --- end npc-engine ---
from sentient_core.actions import is_protected_quest_item, process_npc_action_tags
from sentient_core.compat import LegacyRuntimeBridge
from sentient_core.conversation import (
    ConversationSessions,
    compose_turn_message,
    conversation_signature,
    fingerprint,
    parse_multi_speaker_lines,
    resolve_roster_speaker,
)
from sentient_core.http_local import urlopen_local
from sentient_core.model_stream import StreamStopped, parse_engine_action_tags, stream_lines, stream_sentences, stream_text
from sentient_core.snapshot import gate_addressees, read_scene_authority
from sentient_core.settings import debug_enabled, read_setting
from sentient_core import fieldcraft
from sentient_core.lessons import clear_lessons, lesson_turn
from sentient_core.vision import BackgroundVisionGate, BackgroundVisionObservation
from game_memory import memory_write_lock, get_world_dir, get_primary_config_dir, ensure_world_dir

_canonical_bridge = LegacyRuntimeBridge()
_PAIR_SCENE_COOLDOWN: dict[tuple[str, ...], float] = {}
_PAIR_RECENT_LINES: dict[tuple[str, ...], list[dict]] = {}  # lines a pair already said in earlier scenes

def _pair_scope_key(world_id, active_cell, participants):
    return (str(world_id), str(active_cell).casefold(), *sorted(
        str(p.get("instance_id") or p.get("refId") or p.get("id") or "").casefold()
        for p in participants if isinstance(p, dict)))
_POSE_ACTOR_CACHE: dict[str, dict[str, str]] = {}
_vision_gate = BackgroundVisionGate()
_conversations = ConversationSessions()
_ENV_JSON_WRITE_LOCK = threading.Lock()


def _payload_command(payload):
    try:
        value = json.loads(payload) if isinstance(payload, str) else payload
        return str(value.get("command", "")).lower() if isinstance(value, dict) else ""
    except Exception:
        return ""


def ingest_live_payload(payload, engine):
    """Record canonical telemetry while preserving the legacy response path."""
    command = _payload_command(payload)
    if command == "player_pose":  # live-map telemetry, once a second: never stored as an event
        return None
    chat_commands = {"dialogue", "listen_to_conversation", "player_speak", "player_thoughts"}
    if command in chat_commands:
        _vision_gate.begin_chat()
    if command in {"background_vision", "vision_observation"} and not _vision_gate.can_start_background_probe():
        request_id = ""
        try:
            value = json.loads(payload) if isinstance(payload, str) else payload
            request_id = str(value.get("request_id") or value.get("event_id") or "")
        except Exception:
            pass
        return {"event_id": request_id, "vision_blocked": True, "event_type": "vision.paused"}
    result = _canonical_bridge.ingest(payload, engine)
    if isinstance(result, dict) and command in chat_commands:
        result["vision_chat_active"] = True
    return result


CORE_SHADOW_COMMANDS = {"dialogue", "listen_to_conversation", "player_speak", "player_thoughts"}


def _log_core_shadow(req_obj, response):
    """Log the core's perception decision beside the legacy response. Never changes the response."""
    try:
        if not isinstance(req_obj, dict):
            return
        command = str(req_obj.get("command", "")).lower()
        if command not in CORE_SHADOW_COMMANDS:
            return
        request_id = req_obj.get("request_id") or req_obj.get("requestId") or ""
        context = req_obj.get("_canonical_context")
        core = context.get("core_scene") if isinstance(context, dict) else None
        if not isinstance(core, dict):
            print(f"[SENTIENT CORE SHADOW] cmd={command} request={request_id} core=none (no canonical context)")
            return
        if "error" in core:
            print(f"[SENTIENT CORE SHADOW] cmd={command} request={request_id} core_error={core['error']}")
            return
        legacy_mode = None
        try:
            decoded = json.loads(response) if isinstance(response, str) else None
            if isinstance(decoded, dict):
                legacy_mode = decoded.get("mode")
        except Exception:
            legacy_mode = None
        core_detected = bool(core.get("detected_player"))
        divergent = (
            (legacy_mode == "eavesdrop" and core_detected)
            or (legacy_mode == "player_speak" and not core_detected)
        )
        print(
            f"[SENTIENT CORE SHADOW] cmd={command} request={request_id} "
            f"core_mode={core.get('mode')} core_npcs={len(core.get('npc_ids', []))} "
            f"core_detected={core_detected} legacy_mode={legacy_mode or 'n/a'} "
            f"divergent={'yes' if divergent else 'no'}"
        )
    except Exception as exc:
        print(f"[SENTIENT CORE SHADOW WARNING] {exc}")

def init_windows_terminal():
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            # Clear ENABLE_QUICK_EDIT_MODE (0x0040) and set ENABLE_EXTENDED_FLAGS (0x0080)
            h_stdin = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(h_stdin, ctypes.byref(mode)):
                new_mode = (mode.value & ~0x0040) | 0x0080
                kernel32.SetConsoleMode(h_stdin, new_mode)
            # Enable ENABLE_VIRTUAL_TERMINAL_PROCESSING (0x0004) for full ANSI colors
            h_stdout = kernel32.GetStdHandle(-11) # STD_OUTPUT_HANDLE
            out_mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(h_stdout, ctypes.byref(out_mode)):
                kernel32.SetConsoleMode(h_stdout, out_mode.value | 0x0004)
        except Exception:
            pass

init_windows_terminal()
disable_windows_quickedit = init_windows_terminal

_PROBLEM_TAG = re.compile(r"^\s*\[[^\]]*\b(ERROR|WARNING)\]")

class Logger(object):
    """daemon_debug.log gets every line. The console window gets only the plain-language
    feed (sentient_core.console), which includes each error and warning."""

    def __init__(self, filename="daemon_debug.log"):
        self.filename = filename
        # Each daemon start begins a fresh log. The previous session is kept as
        # daemon_debug.log.old, so the run before a restart stays readable.
        if os.path.exists(filename) and os.path.getsize(filename) > 0:
            try:
                # One step, so a log still held open by an older daemon keeps both
                # files intact (this start then appends) instead of losing the .old copy.
                os.replace(filename, filename + ".old")
            except OSError:
                pass
        self.log = open(filename, "a", encoding="utf-8", errors="ignore")
        self.log.write(f"\n--- DAEMON STARTED AT {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
        self.log.flush()
        self._line_start = True

    def write(self, message):
        # Every log line starts with the time, so a slow step shows where it spent its seconds.
        out = []
        for chunk in str(message).splitlines(keepends=True):
            if self._line_start and chunk.strip():
                now = time.time()
                chunk = f"{time.strftime('%H:%M:%S', time.localtime(now))}.{int(now % 1 * 1000):03d} {chunk}"
            out.append(chunk)
            self._line_start = chunk.endswith("\n")
        self.log.write("".join(out))
        self.log.flush()
        for line in str(message).splitlines():
            if line.startswith("Traceback (most recent call last):"):
                console.feed("Unexpected error. The details are in daemon_debug.log.", "error", log=False)
                continue
            problem = _PROBLEM_TAG.match(line)
            if problem:
                console.feed(console.plain(line), "error" if problem.group(1) == "ERROR" else "warn", log=False)

    def flush(self):
        self.log.flush()

def global_exception_handler(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    import traceback
    tb_lines = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    banner = f"""
================================================================================
[AI CORE DIAGNOSTIC REPORT]
AN UNHANDLED ERROR OCCURRED IN THE SENTIENT CREATION ENGINE DAEMON!
Please copy and send 'daemon_debug.log' to the developer for examination:
--------------------------------------------------------------------------------
{tb_lines}================================================================================
"""
    sys.stdout.write(banner)
    sys.stdout.flush()

def install_daemon_logging():
    """Route every line and uncaught error into daemon_debug.log, and show the
    plain-language feed (sentient_core.console) on the console this daemon started with.

    Called only from main(), so importing this module (tests, probes, tools) never
    rotates the live log or writes a false "DAEMON STARTED" header.
    """
    console.attach(sys.stdout)
    sys.stdout = Logger()
    sys.stderr = sys.stdout
    sys.excepthook = global_exception_handler

ENV_PATH = ".env"
should_shutdown = False
# memory_write_lock imported from game_memory
bg_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="AICoreBG")
server_socket = None
_shutdown_ref: list[bool] = [False]   # shared mutable ref for game_ipc

LLM_CONFIG = llm_client.LLM_CONFIG

def parse_env():
    env_file = next((candidate for candidate in [ENV_PATH, ".env.txt"] if os.path.exists(candidate)), None)
    env_dict = {}
    if env_file:
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    env_dict[k.strip()] = v.strip()
        except Exception as e:
            print(f"[AI CORE ERROR] Error reading {env_file}: {e}")
            return None, None, None, None
    elif not os.environ.get("API_PROVIDER"):
        print("[AI CORE ERROR] No .env file or explicit process API_PROVIDER; no model started.")
        return None, None, None, None

    # Process-only overrides let a disposable QA daemon use its own credentials/config.
    # No .env creation or mutation, no inferred provider from unrelated credentials.
    keys = ("API_PROVIDER", "GEMINI_API_KEY", "PRIMARY_MODEL", "MODEL_NAME",
            "LIGHTWEIGHT_MODEL", "OPENROUTER_API_KEY", "OPENROUTER_MODEL",
            "LOCAL_LLM_URL", "LOCAL_LLM_MODEL", "LOCAL_LLM_API_KEY")
    for key in keys:
        if key in os.environ:
            env_dict[key] = os.environ[key].strip()
    provider = env_dict.get("API_PROVIDER", "local").strip().lower()
    if provider not in ("gemini", "openrouter", "local"):
        print(f"[AI CORE ERROR] Unsupported provider {provider!r}; no model started.")
        return None, None, None, None
    api_key = env_dict.get("GEMINI_API_KEY", "")
    model_name = (os.environ.get("PRIMARY_MODEL") or os.environ.get("MODEL_NAME") or
                  env_dict.get("MODEL_NAME") or env_dict.get("PRIMARY_MODEL") or "google/gemma-4-e2b").strip()
    fallback_model = ""
    lightweight_model = env_dict.get("LIGHTWEIGHT_MODEL", "google/gemma-4-e2b")
    openrouter_api_key = env_dict.get("OPENROUTER_API_KEY", "")
    openrouter_model = env_dict.get("OPENROUTER_MODEL", "")
    local_llm_url = env_dict.get("LOCAL_LLM_URL", "http://127.0.0.1:1234/v1")
    local_llm_model = env_dict.get("LOCAL_LLM_MODEL", "google/gemma-4-e2b")
    local_llm_api_key = env_dict.get("LOCAL_LLM_API_KEY", "lm-studio")

    if provider == "openrouter":
        if not openrouter_api_key or openrouter_api_key.startswith("YOUR_"):
            print("[AI CORE ERROR] OPENROUTER_API_KEY missing or placeholder; no provider fallback.")
            return None, None, None, None
        api_key = openrouter_api_key
        model_name = openrouter_model or model_name
        lightweight_model = model_name
    elif provider == "local":
        api_key = local_llm_api_key or "local"
        model_name = local_llm_model or model_name
        lightweight_model = local_llm_model or lightweight_model
    elif not api_key or api_key.startswith("YOUR_"):
        print("[AI CORE ERROR] GEMINI_API_KEY missing or placeholder; no provider fallback.")
        return None, None, None, None

    sentient_voice.init_voice_config(env_dict)
    LLM_CONFIG.update(provider=provider, openrouter_api_key=openrouter_api_key,
        openrouter_model=openrouter_model or model_name, local_llm_url=local_llm_url,
        local_llm_model=local_llm_model or model_name, local_llm_api_key=local_llm_api_key,
        gemini_api_key=env_dict.get("GEMINI_API_KEY", ""), api_key=api_key,
        model_name=model_name, fallback_model="", lightweight_model=lightweight_model)
    return api_key, model_name, fallback_model, lightweight_model

# get_primary_config_dir and get_world_dir are imported from game_memory.
def open_db(world_id):  # forwarder â†’ game_memory.open_db
    return game_memory.open_db(world_id)


def check_and_import_game_database(world_id):  # forwarder â†’ game_memory
    return game_memory.check_and_import_game_database(world_id)


def check_and_import_custom_lore(world_id):  # forwarder â†’ game_memory
    return game_memory.check_and_import_custom_lore(world_id)


def fork_world_memories(old_world_id, new_world_id):  # forwarder â†’ game_memory
    return game_memory.fork_world_memories(old_world_id, new_world_id)


def get_clean_name_for_display(world_id, entity_id, name, **kwargs):  # forwarder â†’ game_memory
    return game_memory.get_clean_name_for_display(world_id, entity_id, name, **kwargs)


def get_clean_memory_file_prefix(world_id, entity_id):
    if entity_id == "Narrator":
        return "Narrator"
    if entity_id == "Eavesdrop_Session":
        return "Eavesdrop_Session"

    base_id = str(entity_id or "")
    if "#" in base_id:
        base_id = base_id.split("#", 1)[0]
    elif not re.fullmatch(r"(?:0x)?[0-9a-fA-F]{8}", base_id):
        while base_id and base_id[-1].isdigit():
            base_id = base_id[:-1]
        
    npc_name = base_id
    db = open_db(world_id)
    if db:
        cursor = db.cursor()
        sql = "SELECT name FROM game_database WHERE id = ?;"
        try:
            cursor.execute(sql, (base_id,))
            row = cursor.fetchone()
            if row and row[0]:
                npc_name = row[0]
        except Exception as e:
            print(f"[ERROR] SQL get_clean_memory_file_prefix error: {e}")
        db.close()
        
    display_name = get_clean_name_for_display(world_id, entity_id, npc_name)
    
    clean_name = ""
    for c in display_name:
        if c in '\\/:*?"<>|':
            clean_name += '_'
        elif c == ' ':
            clean_name += '_'
        else:
            clean_name += c
            
    return f"Memory_{clean_name}"

def save_memory(world_id, entity_id, mem, *, expected_snapshot=None, capture_snapshot=False):
    def _sanitize_st(entry):
        if isinstance(entry, dict):
            return {**entry, "text": clean_utf8_to_ansi(entry.get("text", ""))}
        return clean_utf8_to_ansi(str(entry))

    clean_st = [_sanitize_st(e) for e in mem.get("short_term", [])]
    clean_chunks = [clean_utf8_to_ansi(e) for e in mem.get("intermediate_chunks", [])]
    clean_lt = clean_utf8_to_ansi(mem.get("long_term_summary", ""))
    clean_perm = [clean_utf8_to_ansi(e) for e in mem.get("permanent_entries", [])]

    db = open_db(world_id)
    if db:
        cursor = db.cursor()
        try:
            with memory_write_lock:
                if expected_snapshot is not None:
                    # Compare and replace in one transaction, after the slow model call.
                    cursor.execute("BEGIN IMMEDIATE")
                    cursor.execute(
                        "SELECT long_term_summary, intermediate_chunks, short_term, permanent_entries "
                        "FROM character_memory WHERE world_id = ? AND LOWER(npc_id) = LOWER(?)",
                        (world_id, entity_id),
                    )
                    current = cursor.fetchone()
                    if not current or tuple(current) != expected_snapshot:
                        db.rollback()
                        db.close()
                        return
                cursor.execute(
                    "DELETE FROM character_memory WHERE world_id = ? AND LOWER(npc_id) = LOWER(?);",
                    (world_id, entity_id),
                )
                cursor.execute(
                    """INSERT OR REPLACE INTO character_memory
                       (world_id, npc_id, long_term_summary, intermediate_chunks, short_term, permanent_entries)
                       VALUES (?, ?, ?, ?, ?, ?);""",
                    (
                        world_id,
                        entity_id,
                        clean_lt,
                        json.dumps(clean_chunks),
                        json.dumps(clean_st),
                        json.dumps(clean_perm),
                    ),
                )
                db.commit()
            heard_memory.remember_memory_entries(world_id, entity_id, "", clean_st)
        except Exception as e:
            print(f"[AI SQLITE ERROR] Failed to save memory to SQLite: {e}")
            db.close()
            return
        db.close()
        if capture_snapshot:
            return clean_lt, json.dumps(clean_chunks), json.dumps(clean_st), json.dumps(clean_perm)



def load_memory(world_id, entity_id):
    """No AI summaries: stored long-term summaries and chunks are never loaded (and the next save clears them)."""
    data = _load_memory_with_summaries(world_id, entity_id)
    data["long_term_summary"] = ""
    data["intermediate_chunks"] = []
    return data


def _load_memory_with_summaries(world_id, entity_id):
    loaded = False
    mem = {
        "long_term_summary": "",
        "intermediate_chunks": [],
        "short_term": [],
        "permanent_entries": []
    }
    
    db = open_db(world_id)
    if db:
        cursor = db.cursor()
        sql = "SELECT long_term_summary, intermediate_chunks, short_term, permanent_entries, world_id FROM character_memory WHERE LOWER(npc_id) = LOWER(?) AND world_id = ? LIMIT 1;"
        try:
            cursor.execute(sql, (entity_id, world_id))
            row = cursor.fetchone()
            if row:
                mem["long_term_summary"] = row[0] or ""
                mem["intermediate_chunks"] = json.loads(row[1]) if row[1] else []
                raw_st = json.loads(row[2]) if row[2] else []
                mem["short_term"] = [
                    m for m in raw_st
                    if not (
                        isinstance(m, dict)
                        and (
                            (m.get("text") or "").strip().startswith("Speak a short (1-2 sentences)")
                            or (m.get("text") or "").strip().startswith("Deliver an in-character initial greeting")
                        )
                    )
                ]
                mem["permanent_entries"] = json.loads(row[3]) if row[3] else []
                loaded = True
        except Exception as e:
            print(f"[AI SQLITE ERROR] Failed to load memory from SQLite: {e}")
        db.close()
        
    if not loaded:
        prefix = get_clean_memory_file_prefix(world_id, entity_id)
        world_dir = get_world_dir(world_id)
        if entity_id not in ("Narrator", "Eavesdrop_Session"):
            npc_folder_name = prefix
            if npc_folder_name.startswith("Memory_"):
                npc_folder_name = npc_folder_name[7:]
            target_dir = os.path.join(world_dir, "NPCs", npc_folder_name)
        else:
            target_dir = world_dir
            
        fst_p = os.path.join(target_dir, f"{prefix}_ShortTerm.json")
        fint_p = os.path.join(target_dir, f"{prefix}_Intermediate.json")
        flt_p = os.path.join(target_dir, f"{prefix}_LongTerm.json")
        fperm_p = os.path.join(target_dir, f"{prefix}_Permanent.json")
        
        if os.path.exists(fst_p) and os.path.exists(fint_p) and os.path.exists(flt_p) and os.path.exists(fperm_p):
            try:
                with open(fst_p, 'r', encoding='utf-8') as f:
                    raw_st = json.load(f).get("short_term", [])
                    mem["short_term"] = [
                        m for m in raw_st 
                        if not (m.get("text") or "").strip().startswith("Speak a short (1-2 sentences)")
                        and not (m.get("text") or "").strip().startswith("Deliver an in-character initial greeting")
                    ]
                with open(fint_p, 'r', encoding='utf-8') as f:
                    mem["intermediate_chunks"] = json.load(f).get("intermediate_chunks", [])
                with open(flt_p, 'r', encoding='utf-8') as f:
                    mem["long_term_summary"] = json.load(f).get("long_term_summary", "")
                with open(fperm_p, 'r', encoding='utf-8') as f:
                    mem["permanent_entries"] = json.load(f).get("permanent_entries", [])
                loaded = True
                save_memory(world_id, entity_id, mem)
            except Exception as e:
                print(f"[AI CORE ERROR] Error reading memory files: {e}")
        else:
            legacy_p = os.path.join(world_dir, f"ai_memory_{entity_id}.json")
            if not os.path.exists(legacy_p):
                legacy_p = os.path.join(world_dir, f"Memory_{prefix}.json")
            if os.path.exists(legacy_p):
                try:
                    with open(legacy_p, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                        mem["long_term_summary"] = data.get("long_term_summary", "")
                        mem["intermediate_chunks"] = data.get("intermediate_chunks", [])
                        mem["short_term"] = data.get("short_term", [])
                        mem["permanent_entries"] = data.get("permanent_entries", [])
                    loaded = True
                    print(f"[AI CORE HUB] Fallback loaded memory from legacy JSON for '{entity_id}'")
                    save_memory(world_id, entity_id, mem)
                except Exception as e:
                    print(f"[AI CORE ERROR] Error reading legacy memory file: {e}")
                    
    return mem

def save_action_log(world_id, act):
    # Sanitize all tiers before saving so no raw Unicode curly quotes reach SQLite
    clean_short = [clean_utf8_to_ansi(e) for e in act.get("short_term", [])]
    clean_intermediate = [clean_utf8_to_ansi(e) for e in act.get("intermediate_chunks", [])]
    clean_longterm = clean_utf8_to_ansi(act.get("long_term_summary", ""))
    
    db = open_db(world_id)
    if db:
        cursor = db.cursor()
        sql = """INSERT OR REPLACE INTO action_logs 
                 (world_id, long_term_summary, intermediate_chunks, short_term) 
                 VALUES (?, ?, ?, ?);"""
        try:
            with memory_write_lock:
                cursor.execute(sql, (
                    world_id,
                    clean_longterm,
                    json.dumps(clean_intermediate),
                    json.dumps(clean_short)
                ))
                db.commit()
        except Exception as e:
            print(f"[AI SQLITE ERROR] Failed to save ActionLog to SQLite: {e}")
        db.close()

def load_dm_state(world_id):
    state = {
        "archetype": PROFILE.chronicler_title,
        "mood": "Immersive",
        "notes": LORE.CHRONICLE_NOTES
    }
    db = open_db(world_id)
    if db:
        cursor = db.cursor()
        sql = "SELECT archetype, mood, notes FROM dm_campaign_state WHERE world_id = ? LIMIT 1;"
        try:
            cursor.execute(sql, (world_id,))
            row = cursor.fetchone()
            if row:
                state["archetype"] = row[0] or PROFILE.chronicler_title
                state["mood"] = row[1] or "Immersive"
                state["notes"] = row[2] or ""
            else:
                state["archetype"] = PROFILE.chronicler_title
                state["notes"] = LORE.CHRONICLE_NOTES
                state["mood"] = "Immersive"
                
                cursor.execute("INSERT OR REPLACE INTO dm_campaign_state (world_id, archetype, mood, notes) VALUES (?, ?, ?, ?);",
                               (world_id, state["archetype"], state["mood"], state["notes"]))
                db.commit()
        except Exception as e:
            print(f"[AI SQLITE ERROR] Failed to load/init dm_state: {e}")
        db.close()
    return state

def save_dm_state(world_id, state):
    db = open_db(world_id)
    if db:
        cursor = db.cursor()
        sql = """INSERT INTO dm_campaign_state (world_id, archetype, mood, notes) VALUES (?, ?, ?, ?)
                 ON CONFLICT(world_id) DO UPDATE SET archetype=excluded.archetype, mood=excluded.mood, notes=excluded.notes;"""
        try:
            cursor.execute(sql, (world_id, state.get("archetype", PROFILE.chronicler_title), state.get("mood", "Immersive"), state.get("notes", "")))
            db.commit()
        except Exception as e:
            print(f"[AI SQLITE ERROR] Failed to save dm_state: {e}")
        db.close()


def load_action_log(world_id):
    """No AI summaries: stored long-term summaries and chunks are never loaded (and the next save clears them)."""
    data = _load_action_log_with_summaries(world_id)
    data["long_term_summary"] = ""
    data["intermediate_chunks"] = []
    return data


def _load_action_log_with_summaries(world_id):
    loaded = False
    act = {
        "long_term_summary": "",
        "intermediate_chunks": [],
        "short_term": []
    }
    db = open_db(world_id)
    if db:
        cursor = db.cursor()
        sql = "SELECT long_term_summary, intermediate_chunks, short_term FROM action_logs WHERE world_id = ? LIMIT 1;"
        try:
            cursor.execute(sql, (world_id,))
            row = cursor.fetchone()
            if row:
                act["long_term_summary"] = row[0] or ""
                act["intermediate_chunks"] = json.loads(row[1]) if row[1] else []
                act["short_term"] = json.loads(row[2]) if row[2] else []
                loaded = True
        except Exception as e:
            print(f"[AI SQLITE ERROR] Failed to load ActionLog: {e}")
        db.close()
        
    if not loaded:
        world_dir = get_world_dir(world_id)
        fst_p = os.path.join(world_dir, "Global_Action_ShortTerm.json")
        fint_p = os.path.join(world_dir, "Global_Action_Intermediate.json")
        flt_p = os.path.join(world_dir, "Global_Action_LongTerm.json")
        if os.path.exists(fst_p) and os.path.exists(fint_p) and os.path.exists(flt_p):
            try:
                with open(fst_p, 'r', encoding='utf-8') as f:
                    act["short_term"] = json.load(f).get("short_term", [])
                with open(fint_p, 'r', encoding='utf-8') as f:
                    act["intermediate_chunks"] = json.load(f).get("intermediate_chunks", [])
                with open(flt_p, 'r', encoding='utf-8') as f:
                    act["long_term_summary"] = json.load(f).get("long_term_summary", "")
                loaded = True
                save_action_log(world_id, act)
            except Exception as e:
                print(f"[AI CORE ERROR] Error reading action files: {e}")
        else:
            legacy_p = os.path.join(world_dir, "Global_Action_History.json")
            if not os.path.exists(legacy_p):
                legacy_p = os.path.join(world_dir, "ai_actions.json")
            if os.path.exists(legacy_p):
                try:
                    with open(legacy_p, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                        act["long_term_summary"] = data.get("long_term_summary", "")
                        act["intermediate_chunks"] = data.get("intermediate_chunks", [])
                        act["short_term"] = data.get("short_term", [])
                    loaded = True
                    print(f"[AI CORE HUB] Fallback loaded ActionLog from legacy JSON for world '{world_id}'")
                    save_action_log(world_id, act)
                except Exception as e:
                    print(f"[AI CORE ERROR] Error reading legacy action file: {e}")
    return act

def save_quest_log(world_id, ql):
    # Sanitize before saving to SQLite
    clean_short = [clean_utf8_to_ansi(e) for e in ql.get("short_term", [])]
    clean_intermediate = [clean_utf8_to_ansi(e) for e in ql.get("intermediate_chunks", [])]
    clean_longterm = clean_utf8_to_ansi(ql.get("long_term_summary", ""))
    
    db = open_db(world_id)
    if db:
        cursor = db.cursor()
        sql = """INSERT OR REPLACE INTO quest_logs 
                 (world_id, long_term_summary, intermediate_chunks, short_term) 
                 VALUES (?, ?, ?, ?);"""
        try:
            with memory_write_lock:
                cursor.execute(sql, (
                    world_id,
                    clean_longterm,
                    json.dumps(clean_intermediate),
                    json.dumps(clean_short)
                ))
                db.commit()
        except Exception as e:
            print(f"[AI SQLITE ERROR] Failed to save QuestLog to SQLite: {e}")
        db.close()

def compress_quest_log(api_key, model_name, world_id, quest_log):
    """No AI summaries: past journal entries move to the permanent verbatim log, the newest 40 stay."""
    journal = [e for e in quest_log.get("short_term", []) if str(e).startswith("Journal:")]
    if len(journal) >= 40:
        for e in journal[:-40]:
            heard_memory.remember(world_id, "quest_journal", "said", "Journal", str(e), kind="journal")
        drop = set(journal[:-40])
        quest_log["short_term"] = [e for e in quest_log["short_term"] if e not in drop]
    quest_log["intermediate_chunks"] = []

def load_quest_log(world_id):
    """No AI summaries: stored long-term summaries and chunks are never loaded (and the next save clears them)."""
    data = _load_quest_log_with_summaries(world_id)
    data["long_term_summary"] = ""
    data["intermediate_chunks"] = []
    return data


def _load_quest_log_with_summaries(world_id):
    loaded = False
    ql = {
        "long_term_summary": "",
        "intermediate_chunks": [],
        "short_term": []
    }
    db = open_db(world_id)
    if db:
        cursor = db.cursor()
        sql = "SELECT long_term_summary, intermediate_chunks, short_term FROM quest_logs WHERE world_id = ? LIMIT 1;"
        try:
            cursor.execute(sql, (world_id,))
            row = cursor.fetchone()
            if row:
                ql["long_term_summary"] = row[0] or ""
                ql["intermediate_chunks"] = json.loads(row[1]) if row[1] else []
                ql["short_term"] = json.loads(row[2]) if row[2] else []
                loaded = True
        except Exception as e:
            print(f"[AI SQLITE ERROR] Failed to load QuestLog: {e}")
        db.close()
        
    if not loaded:
        world_dir = get_world_dir(world_id)
        fst_p = os.path.join(world_dir, "Quest_ShortTerm.json")
        fint_p = os.path.join(world_dir, "Quest_Intermediate.json")
        flt_p = os.path.join(world_dir, "Quest_LongTerm.json")
        if os.path.exists(fst_p) and os.path.exists(fint_p) and os.path.exists(flt_p):
            try:
                with open(fst_p, 'r', encoding='utf-8') as f:
                    ql["short_term"] = json.load(f).get("short_term", [])
                with open(fint_p, 'r', encoding='utf-8') as f:
                    ql["intermediate_chunks"] = json.load(f).get("intermediate_chunks", [])
                with open(flt_p, 'r', encoding='utf-8') as f:
                    ql["long_term_summary"] = json.load(f).get("long_term_summary", "")
                loaded = True
                save_quest_log(world_id, ql)
            except Exception as e:
                print(f"[AI CORE ERROR] Error reading quest files: {e}")
    return ql

def _format_factions_list(factions):
    """Format faction entries (plugin dicts or legacy strings) into clean display text."""
    if not factions:
        return "None"
    if isinstance(factions, str):
        clean = factions.strip()
        return clean if clean and clean.lower() not in ("none", "null") else "None"
    if not isinstance(factions, (list, tuple)):
        return "None"
    parts = []
    for item in factions:
        if isinstance(item, dict):
            fname = str(item.get("name") or item.get("id") or "").strip()
            if not fname:
                continue
            rname = str(item.get("rank_name") or "").strip()
            rank_num = item.get("rank")
            if rname:
                parts.append(f"{fname} ({rname})")
            elif rank_num is not None and str(rank_num).strip() not in ("", "0"):
                parts.append(f"{fname} (Rank {rank_num})")
            else:
                parts.append(fname)
        elif item is not None:
            text = str(item).strip()
            if text and text.lower() not in ("none", "null"):
                parts.append(text)
    return ", ".join(parts) if parts else "None"


def scene_player_data(request_data, world_id):
    """The player as the game sent them with the request, or as the world last saved them (name and sex)."""
    player = request_data.get("player_data") if isinstance(request_data.get("player_data"), dict) else {}
    if player.get("gender"):
        return player
    name, _race, gender, _class_name, _factions = load_player_status_from_env_json(world_id)
    return {"name": player.get("name") or name, "gender": gender}


def load_player_status_from_env_json(world_id):
    path = os.path.join(get_world_dir(world_id), "environment.json")
    if not os.path.exists(path):
        return "the player", _race_or_missing("", "player: no environment.json data"), _field_or_missing("", "gender", "player: no environment.json data"), _field_or_missing("", "class", "player: no environment.json data"), "None"
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
            player = data.get("player", {})
            name = player.get("name") or "the player"
            race = _race_or_missing(player.get("race"), "player line931")
            gender = _field_or_missing(player.get("gender"), "gender", "player line941")
            class_name = _field_or_missing(player.get("class"), "class", "player line942")
            faction_str = _format_factions_list(player.get("factions", []))
            return name, race, gender, class_name, faction_str
    except Exception as e:
        print(f"[ERROR] load_player_status_from_env_json error: {e}")
        return "the player", _race_or_missing("", "player: no environment.json data"), _field_or_missing("", "gender", "player: no environment.json data"), _field_or_missing("", "class", "player: no environment.json data"), "None"


def _append_organic_quest_context(ss, world_id):
    db = open_db(world_id)
    if not db:
        return
    try:
        rows = db.execute(
            """SELECT title, giver_npc_id, status, faction_id, location, stakes
               FROM custom_quests
              WHERE world_id = ? AND status NOT IN ('completed', 'failed')
              ORDER BY created_at DESC LIMIT 8""",
            (world_id,),
        ).fetchall()
        if not rows:
            return
        ss.append("\n### Organic Narrative Pressures (tracked, not engine actions)")
        for title, giver, status, faction, location, stakes in rows:
            tags = [str(status or "offered")]
            if faction:
                tags.append(f"faction={faction}")
            if location:
                tags.append(f"location={location}")
            if stakes:
                tags.append(f"stakes={stakes}")
            ss.append(f"- {title} (giver: {giver or 'unknown'}; {', '.join(tags)})")
    except Exception as exc:
        print(f"[AI CORE WARNING] Failed to read organic quest seeds: {exc}")
    finally:
        db.close()


def _append_background_vision_context(ss, world_dir):
    # A prior idle-time summary may enrich non-chat work. Never expose even a
    # stale vision result while an active conversation is in flight.
    if _vision_gate.context_for_chat() is None:
        return
    path = os.path.join(world_dir, "background_vision.json")
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as vf:
            observation = json.load(vf)
        ss.append("\n### Idle Background Vision Summary")
        ss.append(f"- **Observed cell**: {observation.get('cell', 'unknown cell')}")
        if observation.get("summary"):
            ss.append(f"- **Summary**: {observation.get('summary')}")
        if observation.get("entities"):
            ss.append(f"- **Recognized entities**: {', '.join(str(item) for item in observation['entities'])}")
        if observation.get("confidence") is not None:
            ss.append(f"- **Confidence**: {observation.get('confidence')}")
    except Exception:
        return


def format_environment_context(world_id):
    world_dir = get_world_dir(world_id)
    path = os.path.join(world_dir, "environment.json")
    if not os.path.exists(path):
        return ""
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception as e:
        print(f"[ERROR] format_environment_context error reading JSON: {e}")
        return ""
        
    cell = data.get("active_cell", "unknown cell")
    player = data.get("player", {}) or {}

    name = player.get("name", "Unknown")
    race = player.get("race", "Unknown")
    gender = player.get("gender", "Unknown")
    class_name = player.get("class", "Unknown")
    level = player.get("level", 1)
    
    vitals_text = prompt_generator.format_vitals(player)
    skills = player.get("skills") or {}
    bounty = int(player.get("bounty") or 0)
    hold_bounties = [h for h in (player.get("hold_bounties") or []) if isinstance(h, dict) and int(h.get("bounty") or 0) > 0]
    standing_stone = str(player.get("standing_stone") or "").strip()
    shouts = [s for s in (player.get("shouts") or []) if isinstance(s, dict) and s.get("name")]
    perks = [p for p in (player.get("perks") or []) if isinstance(p, dict) and p.get("name")]
    companions = [c for c in (player.get("companions") or []) if isinstance(c, dict) and c.get("name")]
    dragon_souls = player.get("dragon_souls")
    is_sneaking = bool(player.get("is_sneaking"))
    weather = data.get("weather") or player.get("weather")
    game_time = data.get("game_time") or player.get("game_time")

    faction_str = _format_factions_list(player.get("factions", []))

    eq_gear = player.get("equipment") or player.get("equipped_gear") or []
    inv = player.get("inventory") or []

    ss = []
    ss.append("### Player Status & Stats")
    ss.append(f"- **Name**: {name} | **Race**: {race} | **Gender**: {gender} | **Level**: {level}")
    ss.append(f"- **Vitals**: {vitals_text}")
    if standing_stone:
        ss.append(f"- **Standing Stone**: {standing_stone}")
    if is_sneaking:
        ss.append("- **Posture**: Sneaking / crouching")
    if game_time or weather:
        tw_parts = []
        if game_time and str(game_time).lower() != "unknown":
            tw_parts.append(f"Time: {game_time}")
        if weather and str(weather).lower() != "unknown":
            tw_parts.append(f"Weather: {weather}")
        if tw_parts:
            ss.append(f"- **World Conditions**: {' | '.join(tw_parts)}")

    if hold_bounties:
        hb_str = ", ".join(f"{h.get('hold')}: {h.get('bounty')} {PROFILE.currency_plural}" for h in hold_bounties)
        ss.append(f"- **Hold Bounties**: {hb_str} (Total: {bounty})")
    elif bounty > 0:
        ss.append(f"- **Bounty**: {bounty} {PROFILE.currency_plural}")

    if faction_str != "None":
        ss.append(f"- **Factions**: {faction_str}")
    if companions:
        ss.append(f"- **Current Followers**: {', '.join(str(c.get('name')) for c in companions)}")
    if shouts or (dragon_souls is not None and int(dragon_souls) > 0):
        shout_names = ", ".join(f"{s['name']} ({s.get('words_unlocked', 1)} words)" for s in shouts[:8]) or "None unlocked"
        ss.append(f"- **Dragonborn Thu'um**: {shout_names} | **Dragon Souls**: {int(dragon_souls or 0)}")
    if perks:
        ss.append(f"- **Notable Perks**: {', '.join(str(p['name']) for p in perks[:12])}")
    if skills:
        skill_parts = [f"{k}: {v}" for k, v in skills.items()]
        ss.append(f"- **Skills**: {', '.join(skill_parts)}")
        
    ss.append("\n### Equipped Gear")
    if eq_gear:
        for item in eq_gear:
            if isinstance(item, dict):
                item_name = item.get("name", "Unnamed")
                item_id = item.get("id")
                gear_str = f"- {item_name}"
                if item_id:
                    gear_str += f" (ID: {item_id})"
                ss.append(gear_str)
            else:
                ss.append(f"- {item}")
    else:
        ss.append("- None")
        
    ss.append("\n### Player Inventory")
    if inv:
        for item in inv:
            if isinstance(item, dict):
                item_name = item.get("name", "Unnamed")
                item_id = item.get("id")
                count = item.get("count", 1)
                inv_str = f"- {item_name} x{count}"
                if item_id:
                    inv_str += f" (ID: {item_id})"
                ss.append(inv_str)
            else:
                ss.append(f"- {item}")
    else:
        ss.append("- Empty")
        
    target = data.get("target")
    if target and target != "null" and isinstance(target, dict):
        t_id = target.get("id")
        if t_id and t_id != "null":
            t_name = target.get("name", "Unknown")
            t_type = target.get("type", "NPC")
            t_race = target.get("race", "Unknown")
            t_gender = target.get("gender", "Unknown")
            t_class = target.get("class", "Unknown")
            t_level = target.get("level", 1)
            t_inv = target.get("inventory") or []
            t_faction = _format_factions_list(target.get("factions") or target.get("faction"))
            t_disp = target.get("disposition")
            t_hp = target.get("health") if isinstance(target.get("health"), dict) else None
            t_mp = target.get("magicka") if isinstance(target.get("magicka"), dict) else None
            t_sp = target.get("stamina") if isinstance(target.get("stamina"), dict) else None
            
            t_attitude = "Friendly / Warm & Receptive"
            if t_disp is not None:
                try:
                    disp = int(t_disp)
                    if disp <= 20: t_attitude = "Hostile / Despises you"
                    elif disp < 50: t_attitude = "Guarded / Cautious"
                    elif disp <= 74: t_attitude = "Friendly / Warm & Receptive"
                    elif disp <= 89: t_attitude = "Very Warm / Fond & Highly Helpful"
                    else: t_attitude = "Adoring / Deeply Affectionate & Devoted"
                except ValueError:
                    pass
                    
            ss.append("\n### Target Status & Stats")
            ss.append(f"- **Name**: {t_name} | **Type**: {t_type} | **Race**: {t_race} | **Gender**: {t_gender}")
            ss.append(f"- **Class**: {t_class} | **Level**: {t_level}")
            if t_hp or t_mp or t_sp:
                th_cur = (t_hp or {}).get("current", 0)
                th_base = (t_hp or {}).get("base", (t_hp or {}).get("max", 0))
                tm_cur = (t_mp or {}).get("current", 0)
                tm_base = (t_mp or {}).get("base", (t_mp or {}).get("max", 0))
                target_vitals = f"- **Target Vitals**: Health {th_cur}/{th_base} | Magicka {tm_cur}/{tm_base}"
                if t_sp:
                    target_vitals += f" | Stamina {t_sp.get('current', 0)}/{t_sp.get('base', t_sp.get('max', 0))}"
                ss.append(target_vitals)
            if t_disp is not None:
                ss.append(f"- **Disposition**: {t_disp} ({t_attitude})")
            if t_faction and t_faction not in ("None", "null"):
                ss.append(f"- **Faction**: {t_faction}")
                
            ss.append("\n### Target Inventory")
            if t_inv:
                for item in t_inv:
                    if isinstance(item, dict):
                        item_name = item.get("name", "Unnamed")
                        item_id = item.get("id")
                        count = item.get("count", 1)
                        t_inv_str = f"- {item_name} x{count}"
                        if item_id:
                            t_inv_str += f" (ID: {item_id})"
                        ss.append(t_inv_str)
            else:
                ss.append("- Empty")
                
    nearby = data.get("nearby_entities", [])
    corpses = [
        e for e in nearby
        if isinstance(e, dict) and (
            bool(e.get("isDead"))
            or "corpse" in str(e.get("type", "")).lower()
            or "dead" in str(e.get("type", "")).lower()
        )
    ]
    if not corpses and isinstance(player.get("bodies_near"), list):
        corpses = [b for b in player["bodies_near"] if isinstance(b, dict)]
    if corpses:
        ss.append("\n### DEAD BODIES & CORPSES PRESENT IN CELL")
        for c in corpses:
            c_name = c.get("name", "Unnamed Corpse")
            c_dist = c.get("distance", 9999)
            ss.append(f"- **DEAD BODY / CORPSE**: {c_name} (Type: {c.get('type')}, Distance: {c_dist} units)")

    ss.append("\n### Surrounding Cell Contents")
    ss.append(f"- **Active Cell**: {cell}")
    if nearby:
        ss.append("| Type | ID | Name | Proximity / Distance |")
        ss.append("| --- | --- | --- | --- |")
        grouped_clutter = {}
        for ent in nearby:
            e_type = ent.get("type", "Other")
            e_id = ent.get("id", "Unknown")
            e_name = ent.get("name", "Unnamed")
            dist = ent.get("distance", 9999)
            spatial_depth = ent.get("spatial_depth") or ent.get("proximity") or ""
            
            is_actor_or_key = any(k in e_type for k in ["NPC", "Creature", "Container", "Door", "Corpse", "Dead"])
            if is_actor_or_key:
                prox_tag = f"{spatial_depth.upper() or 'VICINITY'} ({dist} units)"
                ss.append(f"| {e_type} | {e_id} | {e_name} | {prox_tag} |")
            else:
                key = (e_type, e_id, e_name)
                if key not in grouped_clutter:
                    grouped_clutter[key] = {"count": 1, "min_dist": dist, "max_dist": dist, "depth": spatial_depth}
                else:
                    grouped_clutter[key]["count"] += 1
                    grouped_clutter[key]["min_dist"] = min(grouped_clutter[key]["min_dist"], dist)
                    grouped_clutter[key]["max_dist"] = max(grouped_clutter[key]["max_dist"], dist)
                    
        for (g_type, g_id, g_name), g_info in grouped_clutter.items():
            cnt = g_info["count"]
            d_min, d_max = g_info["min_dist"], g_info["max_dist"]
            dist_str = f"{d_min} units" if d_min == d_max else f"{d_min}-{d_max} units"
            name_display = f"{g_name} (x{cnt})" if cnt > 1 else g_name
            prox_tag = f"{(g_info['depth'] or 'vicinity').upper()} ({dist_str})"
            ss.append(f"| {g_type} | {g_id} | {name_display} | {prox_tag} |")
    else:
        ss.append("- No surrounding entities detected in cell.")

    _append_organic_quest_context(ss, world_id)
    _append_background_vision_context(ss, world_dir)
        
    return "\n".join(ss)

def tokenize(text):
    if not text:
        return []
    words = re.findall(r'\b\w{3,}\b', text.lower())
    stop_words = {'the', 'and', 'you', 'was', 'for', 'with', 'that', 'this', 'from', 'they', 'have'}
    return [w for w in words if w not in stop_words]

def search_game_database(world_id, prompt):
    keywords = tokenize(prompt)[:30]  # Cap to prevent SQLite expression tree overflow
    if not keywords:
        return []
    db = open_db(world_id)
    if not db:
        return []
    
    cursor = db.cursor()
    query_parts = []
    params = []
    for kw in keywords:
        query_parts.append("name LIKE ?")
        params.append(f"%{kw}%")
        
    if not query_parts:
        db.close()
        return []
        
    sql = "SELECT name, id, type FROM game_database WHERE " + " OR ".join(query_parts) + " LIMIT 50"
    try:
        cursor.execute(sql, params)
        rows = cursor.fetchall()
    except Exception as e:
        print(f"[AI RAG ERROR] Game DB SQL error: {e}")
        db.close()
        return []
        
    ranked = []
    for name, entity_id, entity_type in rows:
        tokens = tokenize(name)
        score = sum(1 for kw in keywords if kw in tokens)
        if score > 0:
            ranked.append(((entity_type, name, entity_id), score))
            
    ranked.sort(key=lambda x: x[1], reverse=True)
    results = []
    for (entity_type, name, entity_id), score in ranked[:5]:
        results.append(f"{entity_type}: \"{name}\" (ID: {entity_id})")
    db.close()
    return results

def search_custom_lore(world_id, prompt):
    keywords = tokenize(prompt)[:30]  # Cap to prevent SQLite expression tree overflow
    if not keywords:
        return []
    db = open_db(world_id)
    if not db:
        return []
        
    cursor = db.cursor()
    query_parts = []
    params = []
    for kw in keywords:
        query_parts.append("name LIKE ? OR lore LIKE ?")
        params.extend([f"%{kw}%", f"%{kw}%"])
        
    if not query_parts:
        db.close()
        return []
        
    sql = "SELECT name, lore FROM custom_lore WHERE " + " OR ".join(query_parts) + " LIMIT 50"
    try:
        cursor.execute(sql, params)
        rows = cursor.fetchall()
    except Exception as e:
        print(f"[AI RAG ERROR] Custom lore SQL error: {e}")
        db.close()
        return []
        
    ranked = []
    for name, lore in rows:
        tokens = tokenize(name) + tokenize(lore)
        score = sum(1 for kw in keywords if kw in tokens)
        if score > 0:
            ranked.append(((name, lore), score))
            
    ranked.sort(key=lambda x: x[1], reverse=True)
    results = []
    for (name, lore), score in ranked[:5]:
        results.append(f"{name}: {lore}")
    db.close()
    return results

def retrieve_relevant_narrative(prompt, permanent_entries, top_n=3):
    prompt_tokens = tokenize(prompt)
    if not prompt_tokens or not permanent_entries:
        return []
    ranked = []
    for entry in permanent_entries:
        entry_tokens = tokenize(entry)
        score = sum(1 for pt in prompt_tokens if pt in entry_tokens)
        if score > 0:
            ranked.append((entry, score))
    if not ranked:
        return []
    ranked.sort(key=lambda x: x[1], reverse=True)
    res = []
    for entry, score in ranked[:top_n]:
        res.append(entry)
    return res

def _turn_knowledge_lines(world_id, prompt, narrator_mem, npc_mem, npc_id):
    """Lore and memory looked up for what was just said, as prompt lines (may be empty)."""
    lines = []
    global_rag = (retrieve_relevant_narrative(prompt, narrator_mem.get("permanent_entries", []))
                  if npc_id == "Narrator" else [])
    if global_rag:
        lines.append("### Relevant Global Knowledge")
        lines.extend(f"- {entry}" for entry in global_rag)
        lines.append("")
    if npc_id != "Narrator":
        _recent_text = [str(m.get("text") or "") for m in (npc_mem.get("short_term") or [])[-4:] if isinstance(m, dict)]
        heard = heard_memory.recall(world_id, npc_id, text=prompt, exclude=_recent_text)
        if heard:
            lines.append("### Things you remember hearing (word for word)")
            lines.extend(f"- {entry}" for entry in heard)
            lines.append("")
    if npc_id != "Narrator" and npc_mem.get("permanent_entries"):
        npc_rag = retrieve_relevant_narrative(prompt, npc_mem["permanent_entries"])
        if npc_rag:
            lines.append("### Deep Memory of This Relationship")
            lines.extend(f"- {entry}" for entry in npc_rag)
            lines.append("")
    # The database rows have no actor/visibility fields. Narrator can use the index;
    # NPCs receive their actor-specific canon and scoped local game state elsewhere.
    db_ref_entries = search_game_database(world_id, prompt) if npc_id == "Narrator" else []
    if db_ref_entries:
        lines.append("### Game Database Factsheet (ESM/ESP Records Referenced)")
        lines.extend(f"- {entry}" for entry in db_ref_entries)
        lines.append("")
    custom_lore_entries = search_custom_lore(world_id, prompt) if npc_id == "Narrator" else []
    if custom_lore_entries:
        lines.append("### Custom Lore & Mod Information")
        lines.extend(f"- {entry}" for entry in custom_lore_entries)
        lines.append("")
    return lines

def _feed_player_turn(request_data, prompt, npc_name, greeting):
    """The player's side of a conversation turn, as the console shows it."""
    player = str((request_data.get("player_data") or {}).get("name") or request_data.get("player_name") or "You")
    text = " ".join(str(prompt or "").split())
    if greeting:
        console.feed(f"{player} approaches {npc_name}.", "quiet")
    elif text.startswith("The player "):  # the game's notice of an item exchange
        for mine, theirs in ((" to you", f" to {npc_name}"), (" from you", f" from {npc_name}"), (" by you", f" by {npc_name}")):
            text = text.replace(mine, theirs)
        console.feed(player + text[len("The player"):], "quiet")
    else:
        console.feed(f"{player}: {text}", "player")

def _dialogue_observation(request_data):
    """This request's scene in the canonical shape both engine adapters share."""
    enriched = dict(request_data) if isinstance(request_data, dict) else {}
    # Hydrate missing player/nearby/world fields from persisted environment.json so
    # partial or legacy callers never send a blind scene to the model.
    if not enriched.get("player_data") and not enriched.get("player"):
        world_id = sanitize_world_id(enriched.get("world_id", "default"))
        env_path = os.path.join(get_world_dir(world_id), "environment.json")
        if os.path.exists(env_path):
            try:
                with open(env_path, "r", encoding="utf-8") as ef:
                    saved = json.load(ef)
                if isinstance(saved, dict):
                    if saved.get("player"):
                        enriched["player"] = saved["player"]
                    if not enriched.get("nearby_entities") and saved.get("nearby_entities"):
                        enriched["nearby_entities"] = saved["nearby_entities"]
                    if not enriched.get("active_cell") and saved.get("active_cell"):
                        enriched["active_cell"] = saved["active_cell"]
                    if not enriched.get("weather") and saved.get("weather"):
                        enriched["weather"] = saved["weather"]
                    if not enriched.get("game_time") and saved.get("game_time"):
                        enriched["game_time"] = saved["game_time"]
            except Exception:
                pass
    observation = normalize_observation(
        enriched,
        engine=str(enriched.get("engine") or enriched.get("source") or "unknown"),
        adapter="dialogue_context",
    )["observations"]
    player = enriched.get("player_data") or enriched.get("player")
    if isinstance(player, dict):
        observation["world_progress"] = {
            "quest_progress": player.get("quest_progress"),
            "hold_ownership": player.get("hold_ownership"),
            "civil_war_side": player.get("civil_war_side"),
        }
    return observation

def extract_json_from_text(text):
    if not text:
        return None
    clean = str(text).strip()
    clean = re.sub(r"<(?:thought|think)>.*?</(?:thought|think)>", "", clean, flags=re.DOTALL | re.IGNORECASE)
    clean = re.sub(r"^```(?:json|javascript|js)?\s*", "", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\s*```\s*$", "", clean).strip()
    md_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", clean, re.IGNORECASE)
    candidates = [clean]
    if md_match:
        candidates.insert(0, md_match.group(1).strip())
    first_brace = clean.find("{")
    last_brace = clean.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(clean[first_brace : last_brace + 1])
    first_brack = clean.find("[")
    last_brack = clean.rfind("]")
    if first_brack != -1 and last_brack > first_brack:
        candidates.append(clean[first_brack : last_brack + 1])

    def _try_load(blob):
        blob = blob.strip()
        if not blob:
            return None
        try:
            return json.loads(blob)
        except Exception:
            pass
        # Local models often emit a trailing comma before } or ].
        repaired = re.sub(r",(\s*[}\]])", r"\1", blob)
        try:
            return json.loads(repaired)
        except Exception:
            pass
        try:
            obj, _idx = json.JSONDecoder().raw_decode(blob)
            return obj
        except Exception:
            return None

    for cand in candidates:
        parsed = _try_load(cand)
        if parsed is not None:
            return parsed

    # OpenMW timestamp line-wrap and key quote repair fallback
    try:
        repaired = re.sub(r'\"?([a-zA-Z0-9_]+)\"?\s*:\s*\[\d{2}:\d{2}:\d{2}\.\d{3}\s*[\*\w]?\]\s*(-?\d+)', r'"\1": \2', clean)
        repaired = re.sub(r'\[\d{2}:\d{2}:\d{2}\.\d{3}\s*[\*\w]?\]', '', repaired)
        return _try_load(repaired)
    except Exception:
        pass

    return None


def call_openai_compatible_api(endpoint_url, api_key, model, system_instruction, conversation_history, max_tokens=600, headers_extra=None, response_mime_type=None, should_stop=None, on_sentence=None, on_line=None):
    """Delegate OpenAI-compatible chat completion to `sentient_core.llm_client`."""
    return llm_client.call_openai_compatible_api(
        endpoint_url,
        api_key,
        model,
        system_instruction,
        conversation_history,
        max_tokens=max_tokens,
        headers_extra=headers_extra,
        response_mime_type=response_mime_type,
        should_stop=should_stop,
        on_sentence=on_sentence,
        on_line=on_line,
        wait_for_local_llm=wait_for_autostarted_local_llm,
    )


def call_gemini_api(api_key, model, system_instruction, conversation_history, max_tokens=600, fallback_model=None, response_mime_type=None, should_stop=None, on_sentence=None, on_line=None, response_schema=None):
    """Route a model completion through `sentient_core.llm_client` (local-first default)."""
    return llm_client.call_llm(
        api_key,
        model,
        system_instruction,
        conversation_history,
        config=LLM_CONFIG,
        max_tokens=max_tokens,
        fallback_model=fallback_model,
        response_mime_type=response_mime_type,
        response_schema=response_schema,
        should_stop=should_stop,
        on_sentence=on_sentence,
        on_line=on_line,
        wait_for_local_llm=wait_for_autostarted_local_llm,
    )

def call_gemini_single_prompt(api_key, model, prompt, max_tokens=400, system_instruction=LORE.CHRONICLER_SYSTEM, response_mime_type=None, should_stop=None):
    history = [{"role": "user", "text": prompt}]
    return call_gemini_api(api_key, model, system_instruction, history, max_tokens=max_tokens, response_mime_type=response_mime_type, should_stop=should_stop)

def clean_utf8_to_ansi(text):
    if not text:
        return ""
    replacements = {
        "\u2019": "'",
        "\u2018": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2014": " - ",
        "\u2013": "-",
        "\u2026": "...",
    }
    for k, v in replacements.items():
        text = text.replace(k, v)
    return text.encode('ascii', errors='ignore').decode('ascii')

def strip_memory_markdown(text):
    """Strip markdown formatting from a memory entry so it stores as clean readable text."""
    if not text:
        return text
    import re
    # Remove horizontal rules
    text = re.sub(r'\n\s*\*{3,}\s*\n', '\n', text)
    text = re.sub(r'\n\s*-{3,}\s*\n', '\n', text)
    # Remove markdown headers (## Header, ### Header etc.)
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)
    # Remove bold/italic markers (**text** -> text, *text* -> text)
    text = re.sub(r'\*{2,3}(.*?)\*{2,3}', r'\1', text)
    text = re.sub(r'\*(.*?)\*', r'\1', text)
    # Remove leading bullet dashes that are part of markdown lists
    text = re.sub(r'^\*\s+', '', text, flags=re.MULTILINE)
    # Collapse excessive blank lines to a single newline
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()

def load_target_stats_from_env(world_id, target_id):
    world_dir = get_world_dir(world_id)
    path = os.path.join(world_dir, "environment.json")
    if not os.path.exists(path):
        return None
    try:
        target_low = str(target_id or "").strip().lower()
        target_base = target_low.split("#", 1)[0]
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
            target = data.get("target")
            if target and target != "null" and isinstance(target, dict):
                t_id = str(target.get("id") or "").strip().lower()
                t_inst = str(target.get("instance_id") or "").strip().lower()
                t_key = f"{t_id}#{t_inst}" if (t_id and t_inst and "#" not in t_id) else t_id
                if t_id and (t_key == target_low or t_id == target_low or t_id == target_base):
                    return target
    except Exception as e:
        print(f"[ERROR] load_target_stats_from_env error: {e}")
    return None

def get_or_create_personality(api_key, model_name, world_id, npc_id, npc_name, entity_type):
    """Factual profile only. Never read or generate legacy model-written bios/goals."""
    if str(npc_id or "").casefold() in ("narrator", "eavesdrop_session", "player"):
        return None, None
    try:
        token = lore_check._attested_token()
        mind = _npc_mind.mind()
        db = mind._lore() if mind else None
        keys = mind._key_for(str(npc_id or "").split("#", 1)[0]) if db is not None else []
        if len(keys)!=1:
            return None, None
        row = db.execute("SELECT name,race,class,creature FROM npcs WHERE key=?", (keys[0],)).fetchone()
        if not row or lore_check._attested_token()!=token:
            return None, None
        # Keep class explicitly mechanical, and never infer a residence, relationship,
        # personality, mood, employment or long-term goal from absence of evidence.
        parts=[]
        if row[1]:parts.append("Recorded race: "+str(row[1]))
        if row[2]:parts.append("Recorded class: "+str(row[2]))
        role=_le_public_role(npc_id) if not row[3] else "occupation not established"
        if role!="occupation not established":parts.append("Verified public occupation: "+role)
        if lore_check._attested_token()!=token:return None,None
        return ("; ".join(parts) or None), None
    except (ValueError,RuntimeError,sqlite3.Error) as exc:
        print(f"[LE BIO] factual source unavailable: {exc}")
        return None,None

# ==============================================================================
# BATCH DISCOVERY PRE-GENERATION & INTERACTIVE PRIORITY SYSTEM
# ==============================================================================
active_interactive_lock = threading.Lock()
active_interactive_count = 0
last_interactive_end = 0.0  # time.monotonic() when the last conversation request finished

# Background model calls wait this long after the player's last conversation request. The
# local model server keeps one conversation in its cache, so a background call between
# turns would make the player's next line re-read the whole conversation.
CONVERSATION_QUIET_SECONDS = 45.0

def begin_interactive_request():
    global active_interactive_count
    with active_interactive_lock:
        active_interactive_count += 1

def end_interactive_request():
    global active_interactive_count, last_interactive_end
    with active_interactive_lock:
        active_interactive_count = max(0, active_interactive_count - 1)
        last_interactive_end = time.monotonic()

def background_should_wait():
    """True while the player is in a conversation or spoke in the last
    CONVERSATION_QUIET_SECONDS, so background model calls never delay their reply."""
    with active_interactive_lock:
        return active_interactive_count > 0 or time.monotonic() - last_interactive_end < CONVERSATION_QUIET_SECONDS

_radiant_lock = threading.Lock()
_AMBIENT_BARK_COOLDOWN_SECONDS = 45.0
_ambient_bark_last = {}  # (world_id, npc_id.lower()) -> time.monotonic()
_ambient_bark_lock = threading.Lock()

# 3-Tier Eavesdrop Memory: remember which NPCs had live LOS + detection of the player
# in the current cell within the last 180s (cleared on load/quickload/fork).
_RECENT_SIGHTING_WINDOW_SECONDS = 180.0
_recent_player_sightings = {}  # (world_id, npc_key_lower) -> dict
_recent_sightings_lock = threading.Lock()


def clear_recent_player_sightings(world_id=None):
    """Clear recent player sightings for one world (or all worlds when world_id is None)."""
    with _recent_sightings_lock:
        if world_id is None:
            _recent_player_sightings.clear()
            return
        w_str = str(world_id or "").strip()
        for key in [k for k in _recent_player_sightings if k[0] == w_str]:
            _recent_player_sightings.pop(key, None)


def _infer_actor_race(entity_id, raw_name="", race="", entity_type="NPC", creature_type=""):
    """Return a clean race for the active game, or a creature subtype (see LORE.CREATURE_RACE_TAGS)."""
    etype_low = str(entity_type or "NPC").strip().lower()
    raw_race = str(race or "").strip()
    raw_race_low = raw_race.lower()
    if "creature" in etype_low:
        if raw_race_low in LORE.CREATURE_RACE_TAGS:
            return raw_race_low
        try:
            from sentient_core import name_generator as _ng
            return _ng.classify_creature_category(f"{entity_id or ''} {raw_name or ''}", creature_type=str(creature_type or ""))
        except Exception as e:
            print(f"[RACE ERROR] creature classify failed for {entity_id or raw_name}: {e}")
            return "creature"
    if raw_race and raw_race_low not in ("unknown", "none", "null", "creature", "npc"):
        return raw_race

    probe = f"{entity_id or ''} {raw_name or ''}".lower()
    for tokens, race_name in LORE.INFER_RACE_PROBES:
        if any(tok in probe for tok in tokens):
            return race_name
    return _race_or_missing("", f"actor {entity_id or raw_name}: no live race and no known record")


def _is_generic_actor_identity(entity_id, raw_name="", entity_type="", creature_type=""):
    try:
        from sentient_core import name_generator as _ng
        return bool(
            _ng.is_generic_actor_name(
                str(raw_name or entity_id or ""),
                entity_type=str(entity_type or ""),
                creature_type=str(creature_type or ""),
            )
        )
    except Exception:
        return False


def _canonical_actor_key(entity_id, raw_name="", instance_id="", entity_type="", creature_type=""):
    """Build stable per-instance entity key (`recordId#instance_id`) for generic FO3 actors (base form#reference form)."""
    base_id = str(entity_id or "").strip()
    inst = str(instance_id or "").strip()
    if not base_id:
        return ""
    if "#" in base_id or not inst:
        return base_id
    if not _is_generic_actor_identity(base_id, raw_name, entity_type=entity_type, creature_type=creature_type):
        return base_id
    try:
        from sentient_core import name_generator as _ng
        return str(_ng.canonical_generic_entity_key(base_id, inst, is_generic=True))
    except Exception:
        return f"{base_id}#{inst}"


def _resolve_actor_identity(
    world_id,
    entity_id,
    raw_name,
    *,
    race="",
    gender="",
    role="",
    entity_type="NPC",
    instance_id="",
    creature_type="",
):
    """Resolve canonical (effective_id, display_name) for any NPC/creature (vanilla or modded)."""
    base_id = str(entity_id or "").strip()
    raw_disp = str(raw_name or base_id).strip()
    if not base_id or base_id.lower() in ("player", "narrator"):
        return base_id, raw_disp

    inst = str(instance_id or "").strip()
    ctype = str(creature_type or "").strip()
    effective_id = _canonical_actor_key(base_id, raw_disp, inst, entity_type=entity_type, creature_type=ctype)
    inferred_race = _infer_actor_race(base_id, raw_disp, race, entity_type, creature_type=ctype)
    effective_role = str(role or "").strip() or (
        "creature" if "creature" in str(entity_type or "").lower() else "citizen"
    )
    clean_gender = str(gender or "").strip()

    try:
        display_name = game_memory.get_clean_name_for_display(
            world_id,
            effective_id,
            raw_disp,
            race=inferred_race,
            role=effective_role,
            gender=clean_gender,
            instance_id=inst,
            entity_type=str(entity_type or ""),
            creature_type=ctype,
        )
    except TypeError:
        display_name = game_memory.get_clean_name_for_display(
            world_id,
            effective_id,
            raw_disp,
            race=inferred_race,
            role=effective_role,
        )
    return effective_id, str(display_name or raw_disp).strip()


_POSE_NAME_CACHE = {"world": "", "names": {}, "enabled": True, "checked": 0.0}
# The 1 s live-map pose feed must never compete with a load. One pose is handled at a time (a newer one
# arrives within a second, so a busy pose is dropped), and pose names are only resolved for a world whose
# save state is already set up. Before this, up to 6 poses at once wrote names into the new session's
# database while the load was still copying the save into it; every request waited 10-25 s on SQLite
# locks and the first overheard scene after a load started 30-40 s late.
_POSE_BUSY = threading.Lock()
_WORLDS_SET_UP = set()   # save state copied in (or nothing to copy): the setup step is skipped from now on
_POSE_NAMES_OK = set()   # a request already ran the setup step for this world: pose names may be resolved
_WORLD_SETUP_LOCK = threading.Lock()


def _name_pose_actors(world_id, actors):
    """Give every generic NPC/creature in the 1 s live-map feed its stable generated name.

    Before this, only actors that passed through the close-range nearby snapshot were named, so
    guards and townsfolk farther out on the map (and in the panel list) kept raw titles such as
    "Whiterun Guard". Each actor is resolved once per world and cached; new names are exported to
    actor_names.json, which the plugin reads for subtitles and HUD notices.
    """
    if not isinstance(actors, list) or not world_id or world_id not in _POSE_NAMES_OK:
        return actors
    cache = _POSE_NAME_CACHE
    now = time.time()
    if now - cache["checked"] > 5.0:
        cache["checked"] = now
        try:
            from sentient_core import gameplay as _gp
            cache["enabled"] = _gp.is_on("GENERATED_NAMES_ENABLED")
        except Exception:
            cache["enabled"] = True
    if not cache["enabled"]:
        return actors
    if cache["world"] != world_id:
        cache["world"] = world_id
        cache["names"] = {}
    names = cache["names"]
    out = []
    resolved_now = 0  # each resolve may write the world DB: a few per pose, the rest on the next poses
    for actor in actors:
        if not isinstance(actor, dict):
            out.append(actor)
            continue
        ref = str(actor.get("id") or "").strip()
        raw = str(actor.get("name") or "").strip()
        if not ref or not raw or actor.get("dead"):
            out.append(actor)
            continue
        key = (ref.lower(), raw)
        disp = names.get(key)
        if disp is None and resolved_now >= 3:
            out.append(actor)
            continue
        if disp is None:
            resolved_now += 1
            creature = bool(actor.get("creature"))
            gender = ""
            if "female" in actor:
                gender = "Female" if actor.get("female") else "Male"
            try:
                _eid, disp = _resolve_actor_identity(
                    world_id,
                    str(actor.get("base") or ref).strip(),
                    raw,
                    race=str(actor.get("race") or ""),
                    gender=gender,
                    role=str(actor.get("class") or ("creature" if creature else "citizen")),
                    entity_type="Creature" if creature else "NPC",
                    instance_id=ref,
                )
            except Exception as name_err:
                print(f"[AI CORE WARNING] Live map name not resolved for {ref}: {name_err}")
                disp = raw
            if len(names) > 4000:
                names.clear()
            names[key] = disp or raw
        if disp and disp != raw:
            actor = dict(actor)
            actor["name"] = disp
        out.append(actor)
    return out


def _resolve_actor_dict(world_id, actor_obj):
    """Return a shallow copy of an actor dict with persistent custom name & per-instance key."""
    if not isinstance(actor_obj, dict):
        return actor_obj
    out = dict(actor_obj)
    raw_id = str(out.get("id") or out.get("npc_id") or out.get("record_id") or "").strip()
    if not raw_id or raw_id.lower() in ("player", "narrator"):
        return out
    etype = str(out.get("type") or out.get("entity_type") or "NPC").strip()
    if etype.lower() in ("door", "container", "activator", "static", "item", "weapon", "armor", "book"):
        return out
    stats = out.get("stats") if isinstance(out.get("stats"), dict) else {}
    raw_name = str(out.get("raw_name") or out.get("name") or raw_id).strip()
    inst = str(out.get("instance_id") or "").strip()
    race = out.get("race") or stats.get("race") or ""
    gender = out.get("gender") or stats.get("gender") or ""
    role = out.get("class") or stats.get("class") or etype
    ctype = str(out.get("creature_type") or stats.get("creature_type") or "").strip()
    eff_id, disp_name = _resolve_actor_identity(
        world_id,
        raw_id,
        raw_name,
        race=race,
        gender=gender,
        role=role,
        entity_type=etype,
        instance_id=inst,
        creature_type=ctype,
    )
    out.setdefault("raw_id", raw_id.split("#", 1)[0])
    out.setdefault("raw_name", raw_name)
    out["id"] = eff_id
    if "npc_id" in out:
        out["npc_id"] = eff_id
    out["name"] = disp_name
    inferred_race = _infer_actor_race(raw_id, raw_name, race, etype)
    if not out.get("race") or str(out.get("race")).strip().lower() in ("unknown", "none"):
        out["race"] = inferred_race
    return out


def record_player_sighting(world_id, actor_key, cell, *, player_name="", player_race="", npc_name=""):
    """Record that an actor currently has live LOS + detection of the player in `cell`."""
    w_str = str(world_id or "").strip()
    akey = str(actor_key or "").strip().lower()
    if not w_str or not akey or akey in ("player", "narrator"):
        return
    now = time.monotonic()
    entry = {
        "ts": now,
        "cell": str(cell or "").strip().lower(),
        "player_name": str(player_name or "").strip(),
        "player_race": str(player_race or "").strip(),
        "npc_name": str(npc_name or actor_key).strip(),
    }
    with _recent_sightings_lock:
        _recent_player_sightings[(w_str, akey)] = entry
        if len(_recent_player_sightings) > 512:
            expired = [
                k for k, v in _recent_player_sightings.items()
                if (now - float(v.get("ts") or 0.0)) > _RECENT_SIGHTING_WINDOW_SECONDS
            ]
            for k in expired:
                _recent_player_sightings.pop(k, None)


def _extract_actor_los_and_det(actor_obj):
    if not isinstance(actor_obj, dict):
        return False, False
    los_val = actor_obj.get("los_to_player")
    if los_val is None:
        los_obj = actor_obj.get("line_of_sight")
        if isinstance(los_obj, dict) and los_obj.get("available") is not False:
            los_val = los_obj.get("visible")
    det_val = actor_obj.get("detected_player")
    if det_val is None:
        det_obj = actor_obj.get("detection")
        if isinstance(det_obj, dict) and det_obj.get("available") is not False:
            det_val = det_obj.get("detected")
    return (los_val is True), (det_val is True)


def record_sightings_from_payload(world_id, request_data):
    """Scan any incoming engine payload and record live LOS+detection sightings."""
    if not world_id or not isinstance(request_data, dict):
        return
    p_data = request_data.get("player_data") if isinstance(request_data.get("player_data"), dict) else {}
    active_cell = str(request_data.get("active_cell") or p_data.get("cell") or "").strip()
    player_name = str(p_data.get("name") or "").strip()
    player_race = str(p_data.get("race") or "").strip()

    # Honor explicit negative top-level perception overrides for the primary target NPC
    top_npc_raw = str(request_data.get("npc_id") or "").strip()
    top_target = request_data.get("target_data") if isinstance(request_data.get("target_data"), dict) else {}
    top_inst = str(request_data.get("instance_id") or top_target.get("instance_id") or "").strip()
    top_name = str(request_data.get("npc") or top_target.get("name") or top_npc_raw).strip()
    top_key = _canonical_actor_key(top_npc_raw, top_name, top_inst).lower() if top_npc_raw else ""
    suppressed_keys = set()
    if top_key and (request_data.get("los_to_player") is False or request_data.get("detected_player") is False):
        suppressed_keys.add(top_key)
        suppressed_keys.add(top_npc_raw.lower())

    def _maybe_record(actor_obj):
        if not isinstance(actor_obj, dict):
            return
        raw_id = str(actor_obj.get("id") or actor_obj.get("npc_id") or "").strip()
        if not raw_id or raw_id.lower() in ("player", "narrator"):
            return
        raw_name = str(actor_obj.get("raw_name") or actor_obj.get("name") or raw_id).strip()
        inst = str(actor_obj.get("instance_id") or "").strip()
        eff_key = _canonical_actor_key(raw_id, raw_name, inst).lower()
        if eff_key in suppressed_keys or raw_id.lower() in suppressed_keys:
            return
        has_los, has_det = _extract_actor_los_and_det(actor_obj)
        if has_los and has_det:
            record_player_sighting(
                world_id,
                eff_key,
                active_cell or str(actor_obj.get("cell") or ""),
                player_name=player_name,
                player_race=player_race,
                npc_name=str(actor_obj.get("name") or raw_name),
            )

    for ent in (request_data.get("nearby_entities") or []):
        _maybe_record(ent)
    for part in (request_data.get("participants") or []):
        _maybe_record(part)
    for grp in (request_data.get("candidate_groups") or []):
        if isinstance(grp, list):
            for part in grp:
                _maybe_record(part)
    if top_target:
        _maybe_record(top_target)
    if top_key and request_data.get("los_to_player") is True and request_data.get("detected_player") is True:
        record_player_sighting(
            world_id,
            top_key,
            active_cell,
            player_name=player_name,
            player_race=player_race,
            npc_name=top_name,
        )


def get_recently_detected_speakers(world_id, participants, active_cell=""):
    """Return `(witness_names, meta)` for participants who spotted the player in this cell within 180s."""
    w_str = str(world_id or "").strip()
    if not w_str or not participants:
        return [], {}
    now = time.monotonic()
    cell_low = str(active_cell or "").strip().lower()
    witnesses = []
    seen_names = set()
    meta = {}

    with _recent_sightings_lock:
        for p_obj in participants:
            if not isinstance(p_obj, dict):
                continue
            pid = str(p_obj.get("id") or p_obj.get("npc_id") or "").strip()
            pname = str(p_obj.get("name") or pid).strip()
            raw_name = str(p_obj.get("raw_name") or pname).strip()
            inst = str(p_obj.get("instance_id") or "").strip()
            if not pid:
                continue
            eff_key = _canonical_actor_key(pid, raw_name, inst).lower()
            entry = _recent_player_sightings.get((w_str, eff_key))
            if entry is None and "#" not in eff_key and pid.lower() != eff_key:
                entry = _recent_player_sightings.get((w_str, pid.lower()))
            if not entry:
                continue
            age = now - float(entry.get("ts") or 0.0)
            if age > _RECENT_SIGHTING_WINDOW_SECONDS:
                _recent_player_sightings.pop((w_str, eff_key), None)
                continue
            seen_cell = str(entry.get("cell") or "").strip().lower()
            if cell_low and seen_cell and seen_cell != cell_low:
                continue
            label = pname or str(entry.get("npc_name") or pid)
            if label.lower() not in seen_names:
                seen_names.add(label.lower())
                witnesses.append(label)
            if not meta.get("player_race") and entry.get("player_race"):
                meta["player_race"] = entry["player_race"]
            meta["age_seconds"] = min(float(meta.get("age_seconds", age)), age)
    return witnesses, meta

KNOWN_INITIALIZED_NPCS = set() # Set of (world_id, npc_id.lower())
PENDING_PREGEN_QUEUE = []      # List of candidate dicts
PREGEN_IN_FLIGHT = set()       # (world_id, npc_id.lower()) of bios being written right now
PREGEN_LOCK = threading.Lock()
PREGEN_EVENT = threading.Event()

def _pregen_key(candidate):
    return (candidate.get("world_id"), str(candidate.get("id", "")).lower())

def _take_pregen_batch(limit):
    """Up to `limit` waiting candidates, now counted as in flight."""
    with PREGEN_LOCK:
        batch = PENDING_PREGEN_QUEUE[:limit]
        del PENDING_PREGEN_QUEUE[:len(batch)]
        PREGEN_IN_FLIGHT.update(_pregen_key(c) for c in batch)
    return batch

def _release_pregen_batch(batch, requeue=False):
    """These candidates are no longer in flight; with requeue they wait again, first in line."""
    with PREGEN_LOCK:
        if requeue:
            PENDING_PREGEN_QUEUE[:0] = batch
        PREGEN_IN_FLIGHT.difference_update(_pregen_key(c) for c in batch)

def build_batch_personality_init_prompt(candidates):
    """Legacy entry point disabled: biography generation is not game data."""
    return ""

def discover_and_queue_nearby_entities(world_id, nearby_entities, active_cell):
    """Resolve observed identities without creating biography jobs or invented goals."""
    if not world_id or not isinstance(nearby_entities,list):
        return
    for actor in nearby_entities:
        if not isinstance(actor,dict):continue
        typ=str(actor.get("type") or actor.get("entity_type") or "").casefold()
        if typ not in ("npc","creature"):continue
        if not actor.get("id") and not actor.get("record_id"):continue
        _resolve_actor_dict(world_id,actor)

def _save_pregenerated_bios(w_id, cand_list, raw_json):
    """Reject all legacy model-authored factual profile writes."""
    return 0

def batch_pregen_worker(api_key, default_model, lightweight_model):
    """No model request: attested game records supply factual profiles on demand."""
    print("[LE BIO] Game-data-only profiles; background biography generation disabled.")
    return

def _quest_field_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []


def persist_organic_quest_seed(world_id, quest):
    """Store a narrative quest seed without granting items or changing game state."""
    if not isinstance(quest, dict):
        return None
    title = str(quest.get("title") or "").strip()
    if not title:
        return None
    description = str(quest.get("description") or quest.get("motivation") or "").strip()
    giver = str(
        quest.get("giver_npc_id")
        or quest.get("originating_npc_id")
        or quest.get("origin_npc_id")
        or "Narrator"
    ).strip()
    quest_id = str(quest.get("quest_id") or "").strip()
    if not quest_id:
        seed = json.dumps({"world_id": world_id, "title": title, "giver": giver}, sort_keys=True)
        quest_id = "organic_" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:20]
    quest_id = re.sub(r"[^A-Za-z0-9_.-]", "_", quest_id)[:96]
    db = open_db(world_id)
    if not db:
        return None
    try:
        cur = db.cursor()
        cur.execute("SELECT quest_id FROM custom_quests WHERE quest_id = ?", (quest_id,))
        if cur.fetchone():
            return quest_id
        values = (
            quest_id,
            world_id,
            title,
            description,
            giver,
            str(quest.get("status") or "offered"),
            str(quest.get("faction_id") or "").strip(),
            str(quest.get("motivation") or "").strip(),
            json.dumps(_quest_field_list(quest.get("known_facts")), ensure_ascii=False),
            json.dumps(_quest_field_list(quest.get("unknown_facts")), ensure_ascii=False),
            str(quest.get("stakes") or "").strip(),
            str(quest.get("location") or "").strip(),
            json.dumps(_quest_field_list(quest.get("possible_outcomes")), ensure_ascii=False),
            str(quest.get("player_involvement") or "").strip(),
            json.dumps(_quest_field_list(quest.get("memory_consequences")), ensure_ascii=False),
            json.dumps({"source": "organic_campaign_compression"}, ensure_ascii=False),
        )
        cur.execute(
            """INSERT INTO custom_quests
               (quest_id, world_id, title, description, giver_npc_id, status,
                faction_id, motivation, known_facts, unknown_facts, stakes,
                location, possible_outcomes, player_involvement,
                memory_consequences, provenance)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            values,
        )
        db.commit()
        return quest_id
    finally:
        db.close()


def handle_action_compression(api_key, model_name, world_id, act, custom_sys_prompt):
    if len(act.get("short_term", [])) >= 12:
        if background_should_wait():
            return

        p_name, p_race, p_gender, p_class, p_factions = load_player_status_from_env_json(world_id)
        env_context = format_environment_context(world_id)
        
        quest_log = load_quest_log(world_id)
        narrator_mem = load_memory(world_id, "Narrator")
        state = load_dm_state(world_id)
        dm_title = state.get("archetype", PROFILE.chronicler_title)

        actions_to_compress = list(act.get("short_term", []))
        for _a in actions_to_compress[:-2]:
            heard_memory.remember(world_id, "player_actions", "said", "Player", str(_a), kind="event")
        prompt = prompt_generator.build_unified_action_compression_prompt(
            p_name, p_race, p_gender, p_class, p_factions, env_context, actions_to_compress,
            dm_title, state, quest_log.get("long_term_summary"), quest_log.get("intermediate_chunks"),
            narrator_mem.get("long_term_summary"), narrator_mem.get("intermediate_chunks")
        )
        prompt_generator.write_prompt_logic_info(world_id, "Unified Action Compression & DM Update", None, prompt)
        
        try:
            raw_reply = call_gemini_single_prompt(
                api_key,
                model_name,
                prompt,
                max_tokens=750,
                system_instruction=f"You are the master DM engine and campaign record-keeper for {PROFILE.prompt_game_name}. Output only a valid raw JSON object.",
                response_mime_type="application/json",
                should_stop=background_should_wait,
            )
        except StreamStopped:
            print("[AI CORE DM] Yielded DM pulse to active player conversation; will resume when idle.")
            return
        if raw_reply:
            u_data = extract_json_from_text(raw_reply)
            if u_data and isinstance(u_data, dict):
                # 1. Action Chunk Summary + World Chronicle
                chunk_summary = ""  # no AI summaries (user rule): ignored
                if chunk_summary:
                    clean_chunk = strip_memory_markdown(clean_utf8_to_ansi(chunk_summary))
                    act["intermediate_chunks"].append(clean_chunk)
                    dm_director.record_world_chronicle(world_id, clean_chunk, scope="regional")
                    dm_director.update_player_legend(world_id, deed=clean_chunk)
                    
                # 2. DM Persona Evolution
                new_archetype = u_data.get("dm_archetype")
                new_mood = u_data.get("dm_mood")
                new_notes = u_data.get("dm_notes")
                if new_archetype or new_mood or new_notes:
                    if new_archetype:
                        state["archetype"] = new_archetype
                    if new_mood:
                        state["mood"] = new_mood
                    if new_notes:
                        state["notes"] = new_notes
                    save_dm_state(world_id, state)
                    
                # 3. Quest Journal Entry
                journal_entry = ""  # no AI summaries (user rule): ignored
                if journal_entry:
                    clean_entry = strip_memory_markdown(clean_utf8_to_ansi(journal_entry))
                    if clean_entry:
                        quest_log["short_term"].append(f"Journal: {clean_entry}")
                        compress_quest_log(api_key, model_name, world_id, quest_log)
                        save_quest_log(world_id, quest_log)
                        print(f"[AI CORE JOURNAL] Recorded custom quest path: {clean_entry}")

                organic_quest = u_data.get("organic_quest")
                if isinstance(organic_quest, dict):
                    try:
                        quest_id = persist_organic_quest_seed(world_id, organic_quest)
                        if quest_id:
                            print(f"[AI CORE QUEST] Stored organic quest seed '{quest_id}'.")
                    except Exception as quest_error:
                        print(f"[AI CORE QUEST] Failed to store organic quest seed: {quest_error}")
                        
                # 4. DM Internal Campaign Thought
                dm_thought = ""  # no AI summaries (user rule): ignored
                if dm_thought:
                    clean_thought = strip_memory_markdown(clean_utf8_to_ansi(dm_thought))
                    if clean_thought:
                        narrator_mem["short_term"].append({"role": "model", "text": f"DM Chronicle Thought: {clean_thought}"})
                        handle_compression(api_key, model_name, world_id, "Narrator", narrator_mem, True)
                        save_memory(world_id, "Narrator", narrator_mem)
                        print(f"[AI CORE NARRATOR] Recorded DM internal thought: {clean_thought}")
            else:
                print(f"[AI CORE ERROR] Failed to parse unified action compression JSON. Raw: {raw_reply}")

            # Keep the last 2 actions as rolling short-term continuity after successful compression
            act["short_term"] = actions_to_compress[-2:]
        else:
            # Provider unavailable: keep bounded recent actions without losing everything
            if len(act["short_term"]) > 30:
                act["short_term"] = act["short_term"][-30:]
            return
            
        if False:  # no AI summaries (user rule): mega action summary removed
            try:
                prompt_m = prompt_generator.build_mega_action_compression_prompt(p_name, p_race, p_gender, p_class, p_factions, act.get('long_term_summary', ''), act["intermediate_chunks"])
                prompt_generator.write_prompt_logic_info(world_id, "Mega Action Log Compression", None, prompt_m)
                mega_summary = call_gemini_single_prompt(api_key, model_name, prompt_m, should_stop=background_should_wait)
                if mega_summary:
                    act["long_term_summary"] = mega_summary
                    act["intermediate_chunks"] = []
            except StreamStopped:
                pass

def handle_compression(api_key, model_name, world_id, entity_id, mem, is_narrator):
    short_term_threshold = 12
    intermediate_threshold = 8
    
    if len(mem.get("short_term", [])) >= short_term_threshold:
        if background_should_wait():
            return

        # Keep the last 4 messages intact for immediate conversational continuity while compressing older turns
        if is_narrator:
            to_compress = list(mem["short_term"])
            tail_keep = []
        else:
            to_compress = list(mem["short_term"][:-4]) if len(mem["short_term"]) > 6 else list(mem["short_term"])
            tail_keep = list(mem["short_term"][-4:]) if len(mem["short_term"]) > 6 else list(mem["short_term"][-2:])

        # No AI summaries. NPC words are already in the permanent log (heard_memory, via save_memory);
        # the narrator's dropped entries are logged verbatim here before the trim.
        if is_narrator:
            for _e in to_compress:
                _t = str(_e.get("text") or "") if isinstance(_e, dict) else str(_e)
                heard_memory.remember(world_id, "narrator_log", "said", "Narrator", _t, kind="narration")
        mem["short_term"] = tail_keep
        return
        prompt = prompt_generator.build_short_term_compression_prompt(entity_id, is_narrator, to_compress)
        if not is_narrator:
            prompt += "\nPreserve who said what. Keep claims, plans and rumors distinct from witnessed events."
        prompt_generator.write_prompt_logic_info(world_id, f"Short-term Memory Compression: {entity_id}", None, prompt)
        try:
            chunk_summary = call_gemini_single_prompt(api_key, model_name, prompt, should_stop=background_should_wait)
        except StreamStopped:
            print(f"[AI CORE MEMORY] Yielded compression for '{entity_id}' to active player conversation.")
            return
        if not chunk_summary:
            return
        mem["intermediate_chunks"].append(strip_memory_markdown(clean_utf8_to_ansi(chunk_summary)))
        mem["short_term"] = tail_keep
            
        # Distill relationship facts into permanent_entries so key promises & impressions are never forgotten
        if not is_narrator and mem.get("intermediate_chunks"):
            try:
                prompt_d = prompt_generator.build_distill_relationship_prompt(entity_id, mem.get('long_term_summary', ''), mem["intermediate_chunks"][-4:])
                prompt_generator.write_prompt_logic_info(world_id, f"Relationship Fact Distillation: {entity_id}", None, prompt_d)
                distilled = call_gemini_single_prompt(api_key, model_name, prompt_d, should_stop=background_should_wait)
                if distilled:
                    for line in distilled.split("\n"):
                        line = line.strip()
                        if line.startswith(("- ", "* ")):
                            line = line[2:].strip()
                        if line:
                            dm_director.append_permanent_memory(mem, line, max_entries=100)
            except StreamStopped:
                return
            except Exception as e_distill:
                print(f"[AI CORE ERROR] Failed to distill relationship for {entity_id}: {e_distill}")
            
        if len(mem["intermediate_chunks"]) >= intermediate_threshold:
            try:
                if is_narrator:
                    prompt_p = prompt_generator.build_permanent_history_prompt(mem["intermediate_chunks"])
                    prompt_generator.write_prompt_logic_info(world_id, "Permanent Historical Entries Generation", None, prompt_p)
                    new_entries_str = call_gemini_single_prompt(api_key, model_name, prompt_p, should_stop=background_should_wait)
                    if new_entries_str:
                        for line in new_entries_str.split("\n"):
                            line = line.strip()
                            if line.startswith(("- ", "* ")):
                                line = line[2:].strip()
                            if line:
                                dm_director.append_permanent_memory(mem, line, max_entries=150)
                        mem["intermediate_chunks"] = []
                else:
                    prompt_r = prompt_generator.build_mega_relationship_prompt(entity_id, mem.get('long_term_summary', ''), mem["intermediate_chunks"])
                    prompt_generator.write_prompt_logic_info(world_id, f"Mega Relationship Summary: {entity_id}", None, prompt_r)
                    mega_summary = call_gemini_single_prompt(api_key, model_name, prompt_r, should_stop=background_should_wait)
                    if mega_summary:
                        mem["long_term_summary"] = strip_memory_markdown(clean_utf8_to_ansi(mega_summary))
                        mem["intermediate_chunks"] = []
            except StreamStopped:
                pass

# Prompt functions moved to prompt_generator.py

def distribute_proximity_overhearing(world_id, nearby_entities, exclude_ids, dialogue_entry_text, max_dist=1200.0, event_desc=""):
    """
    Distributes an overheard dialogue event to all living NPCs / creatures within earshot.
    - exclude_ids: list or set of entity IDs / names (lowercased) that participated directly.
    - dialogue_entry_text: text to append to short_term memory.
    - max_dist: distance threshold in game units (default 1200 units ~ 20-25 meters).
    """
    if not nearby_entities or not isinstance(nearby_entities, list):
        return 0

    norm_excludes = {str(eid).strip().lower() for eid in exclude_ids if eid}
    norm_excludes.add("player")

    overheard_count = 0
    for ent in nearby_entities:
        if not isinstance(ent, dict):
            continue
        ent_id = str(ent.get("id") or ent.get("record_id") or "").strip()
        ent_name = str(ent.get("name") or ent_id).strip()
        if not ent_id:
            continue
        if ent_id.lower() in norm_excludes or ent_name.lower() in norm_excludes:
            continue

        ent_type = str(ent.get("type") or ent.get("entity_type") or "").lower()
        is_actor = "npc" in ent_type or "creature" in ent_type or (ent.get("stats") and isinstance(ent.get("stats"), dict))
        if not is_actor:
            continue

        dist = ent.get("distance")
        if dist is not None:
            try:
                dist = float(dist)
            except (ValueError, TypeError):
                dist = 9999.0
        else:
            prox = str(ent.get("proximity", "")).lower()
            dist = 200.0 if prox in ("immediate", "close") else (600.0 if prox in ("vicinity", "near") else 9999.0)

        if dist <= max_dist:
            try:
                b_mem = load_memory(world_id, ent_id)
                recent_texts = [m.get("text", "") for m in b_mem.get("short_term", [])[-4:]]
                if dialogue_entry_text not in recent_texts:
                    b_mem["short_term"].append({
                        "role": "user",
                        "text": dialogue_entry_text
                    })
                    if len(b_mem["short_term"]) > 30:
                        b_mem["short_term"] = b_mem["short_term"][-25:]
                    save_memory(world_id, ent_id, b_mem)
                    overheard_count += 1
            except Exception as e_mem:
                print(f"[AI PROXIMITY OVERHEAR ERROR] Failed to record overheard memory to '{ent_id}': {e_mem}")

    if overheard_count > 0 and event_desc:
        print(f"[AI PROXIMITY OVERHEAR] {overheard_count} nearby bystander(s) overheard: {event_desc}")
    return overheard_count

def save_player_dialogue_memory(world_id, p_name, entry_role, text):
    """
    Saves an interaction or overheard event into the player character's persistent memory.
    """
    try:
        if not p_name or p_name.lower() in ("you", "the player"):
            try:
                p_name_env, _, _, _, _ = load_player_status_from_env_json(world_id)
                if p_name_env and p_name_env.lower() not in ("you", "the player"):
                    p_name = p_name_env
            except Exception:
                pass
        safe_pname = re.sub(r'[^a-zA-Z0-9_]', '_', p_name)
        player_id = f"player_{safe_pname}"
        p_mem = load_memory(world_id, player_id)
        recent_texts = [m.get("text", "") for m in p_mem.get("short_term", [])[-4:]]
        if text not in recent_texts:
            p_mem["short_term"].append({"role": entry_role, "text": text})
            if len(p_mem["short_term"]) > 35:
                p_mem["short_term"] = p_mem["short_term"][-30:]
            save_memory(world_id, player_id, p_mem)
    except Exception as pe:
        print(f"[AI CORE ERROR] Failed to update player memory: {pe}")


def trigger_scribe_auto_narration(api_key, model_name, world_id, custom_sys_prompt):
    print("[AI SCRIBE AUTO] Triggering auto-narration at 20 actions milestone...")
    narrator_mem = load_memory(world_id, "Narrator")
    action_log = load_action_log(world_id)
    quest_log = load_quest_log(world_id)
    
    configs = prompt_generator.load_customization_files()
    dm_state = load_dm_state(world_id)
    try:
        player_status = load_player_status_from_env_json(world_id)
    except Exception:
        player_status = ("the player", "wanderer", "survivor", "none", "none")
    dm_prompt, dm_title = prompt_generator.get_dynamic_dm_prompt(world_id, dm_state, player_status, configs)
    print(f"[AI SCRIBE AUTO] Evolving DM Narrator personality selected: {dm_title}")
    
    env_context = format_environment_context(world_id)
    
    recent_events = "The player has performed several actions recently:\n"
    sz = len(action_log.get("intermediate_chunks", []))
    if sz >= 2:
        recent_events += f"- {action_log['intermediate_chunks'][-2]}\n"
        recent_events += f"- {action_log['intermediate_chunks'][-1]}\n"
    elif sz == 1:
        recent_events += f"- {action_log['intermediate_chunks'][0]}\n"
        
    narrator_mem["short_term"].append({"role": "user", "text": recent_events + "\nWrite the next entry in the chronicle based on these events and the environment."})
    
    # Search game database and custom lore for scribe context
    search_query = f"{env_context} {' '.join(action_log.get('short_term', []))}"
    db_ref_entries = search_game_database(world_id, search_query)
    custom_lore_entries = search_custom_lore(world_id, search_query)
    
    sys_prompt_str = prompt_generator.build_auto_narration_prompt(dm_prompt, custom_sys_prompt, quest_log, env_context, action_log, db_ref_entries, custom_lore_entries, configs)
    
    # Write prompt logic info
    prompt_generator.write_prompt_logic_info(world_id, sys_prompt_str, narrator_mem["short_term"], "Write the next entry in the chronicle based on these events and the environment.")
    
    print("[AI SCRIBE AUTO] Querying Gemini...")
    reply = call_gemini_api(api_key, model_name, sys_prompt_str, narrator_mem["short_term"])
    reply = clean_utf8_to_ansi(reply)
    
    # Remove the temporary user prompt entry to keep narrator memory clean
    if narrator_mem["short_term"]:
        narrator_mem["short_term"].pop()
        
    if not reply:
        return
        
    print(f"[AI SCRIBE AUTO] Narrative generated: {reply}")
    clean_reply = strip_memory_markdown(reply.strip())
    
    narrator_mem["short_term"].append({"role": "model", "text": clean_reply})
    handle_compression(api_key, model_name, world_id, "Narrator", narrator_mem, True)
    save_memory(world_id, "Narrator", narrator_mem)


def _evaluate_listen_player_perception(participants, request_data, world_id):
    """Determine 3-tier player perception for overheard/radiant conversations.

    Tier 1: Any participant has BOTH live LOS AND live detection -> player_can_be_included = True.
    Tier 2: Out of sight / undetected NOW, BUT one or more speakers detected the player
            recently (<=180s) in this same cell -> EAVESDROP PRIVACY (cannot see or address
            the player, but remember someone passed through the building/area moments ago).
    Tier 3: Out of sight / undetected NOW and NOT recently detected -> STRICT PRIVACY.
    """
    env_nearby = []
    env_player = {}
    env_cell = ""
    try:
        env_p = os.path.join(get_world_dir(world_id), "environment.json")
        if os.path.exists(env_p):
            with open(env_p, "r", encoding="utf-8") as ef:
                ed = json.load(ef)
                env_nearby = ed.get("nearby_entities") or []
                env_player = ed.get("player") or {}
                env_cell = str(ed.get("active_cell") or "").strip()
    except Exception as e:
        print(f"[AI CORE LISTEN] Stealth env load fallback: {e}")

    req_nearby = request_data.get("nearby_entities") or []
    nearby_pool = req_nearby if req_nearby else env_nearby
    p_data = request_data.get("player_data") or env_player or {}
    p_skills = p_data.get("skills") or {}
    sneak_val = int(p_skills.get("Sneak") or p_skills.get("sneak") or 5)
    active_cell = str(request_data.get("active_cell") or p_data.get("cell") or env_cell or "").strip()

    def _find_nearby_match(pid, pname, p_inst=""):
        pid_l = str(pid or "").strip().lower()
        pid_base = pid_l.split("#", 1)[0]
        p_inst_l = str(p_inst or "").strip().lower()
        pname_l = str(pname or "").strip().lower()
        fallback = None
        for ent in nearby_pool:
            if not isinstance(ent, dict):
                continue
            eid = str(ent.get("id") or "").strip().lower()
            e_inst = str(ent.get("instance_id") or "").strip().lower()
            e_key = f"{eid}#{e_inst}" if (eid and e_inst and "#" not in eid) else eid
            ename = str(ent.get("name") or "").strip().lower()
            if pid_l and (eid == pid_l or e_key == pid_l):
                return ent
            if p_inst_l and e_inst and e_inst == p_inst_l and pid_base and eid.split("#", 1)[0] == pid_base:
                return ent
            if fallback is None and ((pid_base and eid == pid_base and not p_inst_l) or (pname_l and ename == pname_l)):
                fallback = ent
        return fallback

    min_d = 9999
    any_los = False
    any_detected = False
    any_both = False
    saw_explicit_perception = False

    for p_obj in participants:
        pid = p_obj.get("id")
        pname = p_obj.get("name")
        p_inst = p_obj.get("instance_id") or ""
        ent = _find_nearby_match(pid, pname, p_inst)

        dist = p_obj.get("distance_to_player")
        if dist is None and ent is not None:
            dist = ent.get("distance")
        if dist is not None:
            try:
                min_d = min(min_d, int(float(dist)))
            except (TypeError, ValueError):
                pass

        los_val = p_obj.get("los_to_player")
        if los_val is None and ent is not None:
            los_obj = ent.get("line_of_sight")
            if isinstance(los_obj, dict) and los_obj.get("available"):
                los_val = los_obj.get("visible")

        det_val = p_obj.get("detected_player")
        if det_val is None and ent is not None:
            det_obj = ent.get("detection")
            if isinstance(det_obj, dict) and det_obj.get("available"):
                det_val = det_obj.get("detected")

        if los_val is not None or det_val is not None:
            saw_explicit_perception = True
            has_los = (los_val is True)
            has_det = (det_val is True)
            if has_los:
                any_los = True
            if has_det:
                any_detected = True
            if has_los and has_det:
                any_both = True

    if not saw_explicit_perception:
        # Conservative fallback when telemetry lacks LOS/detection: never include the player unless very close & unsneaking.
        any_los = False
        any_detected = False
        any_both = False

    player_can_be_included = bool(any_both)
    recent_witnesses = []
    recently_detected = False

    if not player_can_be_included:
        recent_witnesses, witness_meta = get_recently_detected_speakers(world_id, participants, active_cell)
        recently_detected = bool(recent_witnesses)
        reason = "no line of sight" if not any_los else "player is undetected"
        if recently_detected:
            w_list = ", ".join(recent_witnesses[:4])
            seen_race = str(witness_meta.get("player_race") or "").strip()
            traveler_desc = f"a {seen_race} traveler" if seen_race else "someone"
            where_desc = active_cell or "this area"
            stealth_context = (
                f"EAVESDROP PRIVACY ({reason} right now, ~{min_d} units away, Sneak {sneak_val}, recently spotted by {w_list}): "
                "None of the speakers can see the player right now, and they MUST NOT greet, address, glance at, "
                "or speak to the player, nor assume anyone is actively listening. "
                f"However, {w_list} saw {traveler_desc} in {where_desc} just moments agoâ€”so they know someone may still be "
                "in the building or nearby area and may naturally keep their voices low or stay cautious about what they say."
            )
        else:
            stealth_context = (
                f"STRICT PRIVACY ({reason}, ~{min_d} units away, Sneak {sneak_val}): "
                "None of the speakers have both line of sight to the player and detection of the player. "
                "The player CANNOT be included in this conversation. NEVER mention, notice, greet, glance at, "
                "or refer to the player, a 'stranger', or any 'newcomer'. Speak exclusively with each other in complete privacy."
            )
    elif min_d <= 260 and sneak_val < 30:
        stealth_context = (
            f"The player is standing openly in direct line of sight and detected only {min_d} units away. "
            "The speakers remain focused on their own conversation, though they may naturally lower their voices "
            "or wrap up private remarks ('Hush, we have company...') without turning hostile. The player can hear every word: never talk about them in the third person ('he', 'she', 'this traveler', 'that stranger') or remark on them while they stand within earshot."
        )
    else:
        stealth_context = (
            f"Someone is visible across the room ({min_d} units away), not part of this group. "
            "The speakers remain focused exclusively on each other and their own affairs. The player can hear every word: never talk about them in the third person ('he', 'she', 'this traveler', 'that stranger') or remark on them while they stand within earshot."
        )

    return {
        "min_distance": min_d,
        "explicit_perception": saw_explicit_perception,  # npc-engine: telemetry present or missing
        "any_los": any_los,
        "any_detected": any_detected,
        "player_can_be_included": player_can_be_included,
        "recently_detected": recently_detected,
        "recent_witnesses": recent_witnesses,
        "stealth_context": stealth_context,
    }


def _build_lean_listen_env_context(world_id, active_cell, participants, player_can_be_included, recent_witnesses=None):
    """Build a compact cell & time summary for multi-NPC listening without dumping player inventory/stats."""
    lines = [f"- **Location**: {active_cell or PROFILE.default_region}"]
    try:
        env_p = os.path.join(get_world_dir(world_id), "environment.json")
        if os.path.exists(env_p):
            with open(env_p, "r", encoding="utf-8") as ef:
                ed = json.load(ef)
                w = ed.get("weather") or ed.get("world", {}).get("weather")
                t = ed.get("game_time") or ed.get("time") or ed.get("world", {}).get("time")
                if w:
                    lines.append(f"- **Weather**: {w}")
                if t:
                    lines.append(f"- **Time**: {t}")
    except Exception:
        pass
    present_names = [str(p.get("name") or p.get("id") or "Resident") for p in participants]
    lines.append(f"- **Speakers Present Together**: {', '.join(present_names)}")
    role_bits = []
    for p in participants:
        nm = str(p.get("name") or p.get("id") or "")
        m = re.search(r"\(([^)]+)\)\s*$", nm)
        bits = [b for b in (m.group(1) if m else "", p.get("class"), p.get("faction")) if b and str(b).strip()]
        if nm and bits:
            role_bits.append(f"{nm.split(' (')[0]} is a {', '.join(dict.fromkeys(str(b) for b in bits))}")
    if role_bits:
        lines.append(f"- **Who They Are**: {'; '.join(role_bits)}. Their talk fits this role and this place.")
    lines.append(f"- **What They Are Doing**: standing together here at {active_cell or PROFILE.default_region}, talking.")
    if not player_can_be_included:
        if recent_witnesses:
            lines.append(
                f"- **Player Presence**: Out of sight right now (eavesdropping), though recently spotted in this area by {', '.join(recent_witnesses[:4])} â€” do NOT greet or speak to the player."
            )
        else:
            lines.append("- **Player Presence**: Not visible / undetected â€” strictly excluded from this scene.")
    return "\n".join(lines)


_scene_choices = {}
_scene_choice_lock = threading.Lock()

def _next_direction(kind, options):
    """Use every choice once before reshuffling. Avoid repeats across shuffles."""
    import random
    with _scene_choice_lock:
        remaining, last = _scene_choices.get(kind, ([], None))
        if not remaining:
            remaining = list(options)
            random.shuffle(remaining)
            if len(remaining) > 1 and remaining[-1] == last:
                remaining[0], remaining[-1] = remaining[-1], remaining[0]
        selected = remaining.pop()
        _scene_choices[kind] = remaining, selected
        return selected

def _local_evidence(identity, name, target, cell):
    mind = _npc_mind.mind()
    if not mind:
        return ""
    actor = mind.resolve(identity, name, target, cell)
    facts = mind.knowledge(actor, limit=4)
    if not facts:
        return ""
    # Rotate among relevant passages without feeding every speaker the same material.
    index = _next_direction(("passage", len(facts)), list(range(len(facts))))
    return f"{name} may know this: {facts[index][1]}"

_encounters = {}

_FIGHT_STYLE = (
    "Use plain spoken English with contractions. Shout over the noise. Let anger or worry come through "
    "in what you need from the listener. Vary the length naturally. Give enough detail to understand why. "
    "No speeches, metaphors, proverbs, wordplay, ellipses, stage directions or jokes. "
    "Use only the facts given. No invented history, homes, politics, relatives, injuries or causes of death. "
    "A familiar Skyrim oath is fine if it fits. Names and titles are labels, never story clues."
)


def _combat_opponent_line(request_data, world_id):
    """Who the NPCs are actually facing, so the model never invents guards or an army."""
    try:
        path = os.path.join(get_world_dir(world_id), "environment.json")
        with open(path, "r", encoding="utf-8") as f:
            p = (json.load(f) or {}).get("player") or {}
    except Exception:
        p = {}
    live = request_data.get("player_data") if isinstance(request_data.get("player_data"), dict) else {}
    p = {**p, **{k: v for k, v in live.items() if v}}
    race = p.get("race") or "stranger"
    level = p.get("level")
    gear = []
    for item in p.get("equipment") or []:
        n = item.get("name") if isinstance(item, dict) else item
        if n:
            gear.append(str(n))
    worn = ("wearing " + ", ".join(gear[:5])) if gear else "in plain, unremarkable gear"
    green = isinstance(level, (int, float)) and level <= 5
    look = "an inexperienced-looking lone traveler" if green else "a lone traveler"
    return (f"The only opponent is one {race}, {look}, {worn}. "
            "No guards, soldiers, army or other attackers are here. Judge them only by what you can see. "
            + ("Hardened fighters would see an easy mark, not a threat; fear only makes sense if you are hurt or losing. "
               if green else "")
            + "Do not claim anyone was hit unless the facts say so.")


def _fight_subject(cast, solo=False):
    for key in ("fallen", "heavy_loss", "recent_hit"):
        for actor in cast:
            state = actor.get("fight") or {}
            if not isinstance(state, dict) or not state.get(key):
                continue
            who = actor.get("name") or actor.get("id")
            if key == "fallen":
                if solo:
                    return f"You saw {state[key]} die. Call out to them, then let the silence sink in. No invented blame."
                return (f"{who} saw {state[key]} die. Only the witness knows at first. "
                        "Let the other person hear the news and react to the loss. No blame or assumed friendship.")
            pain = "is badly hurt" if key == "heavy_loss" else "just took a hit"
            return f"{who} {pain}. " + (
                "React to the shock, then try to keep your voice steady." if solo else
                "Let the hurt person speak about it before the other responds. Keep the concern personal.")
    if solo:
        return _next_direction("solo_fight", (
            "You're trying to sound confident. Let the effort show in the second line.",
            "You're angry this is still going on. Say what you want the opponent to understand.",
            "Catch yourself getting scared and talk yourself through the next few seconds.",
        ))
    return _next_direction("pair_fight", (
        "One sizes up the opponent out loud. The other agrees or disagrees based only on what they can see.",
        "One is impatient to finish this. The other wants to be careful. Let them settle it in a few words.",
        "One asks if the other is hurt. Let the answer explain what worried them without inventing a wound.",
        "One mocks the opponent's chances. The other answers with their own honest read of the fight.",
        "One needs to know they won't be left alone. Make the answer matter to them.",
        "One is annoyed at how the other is fighting. The other defends themselves.",
    ))


def _battle_accept(text, recent, facts):
    from difflib import SequenceMatcher
    def words(t):
        return re.findall(r"[\w']+", str(t).casefold())
    tokens = words(text)
    if not tokens:
        return False
    for prior in recent[-12:]:  # this fight's last lines; 45 made almost every new line a 'repeat'
        before = words(prior)
        if before == tokens:
            print(f"[BATTLE] dropped repeated line: {text!r}")
            return False
        if len(tokens) >= 6 and len(before) >= 6:
            common = set(tokens) & set(before)
            if len(common) >= 5 and (len(common) / len(set(tokens) | set(before)) >= .65 or
                                      SequenceMatcher(None, before, tokens).ratio() >= .72):
                print(f"[BATTLE] dropped near-repeat line: {text!r}")
                return False
    # Health samples identify a change, never the wound type, cause or body part.
    if re.search(r"\b(bleed(?:ing)? out|shredded|severed|gutted|broken bones?|gash|wound in|(?:your|my|his|her) (?:arm|leg|ribs?|skull|throat|gut|shoulder) (?:is|are|was|has)|take my axe)\b", text, re.I):
        return False
    for term in re.findall(r"\b(purge|imperials?|legion|stormcloaks?|thalmor|siege|invasion|gates?|village|fortress|reinforcements|brothers?|sisters?|daughter|son|wife|husband)\b", text, re.I):
        if term.casefold().rstrip("s") not in facts.casefold():
            print(f"[BATTLE] dropped line naming '{term}' (not in this fight): {text!r}")
            return False
    recent.append(text)
    return True

def _battle_line(text, recent, facts):
    # Keep the subtitle, voice input and remembered line in sync.
    text = re.sub(r"(?:\.(?:\s*\.)+|\u2026+)\s*", " ", text).strip()
    text = re.sub(r"\s+([!?,.;:])", r"\1", text)
    if text and text[-1] not in ".!?":
        text += "!"
    if _battle_accept(text, recent, facts):
        return text
    # Drop an unsupported sentence without replaying fragments of a duplicate line.
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    if len(parts) < 2 or _battle_accept(text, [], facts):
        return ""
    return " ".join(part for part in parts if len(part.split()) >= 5 and _battle_accept(part, recent, facts))

_PROMPT_ECHO = re.compile(
    r"\b(?:write (?:exactly|only)\b|reply with exactly|lines so far\b|each speaker picks up|"
    r"let the exchange (?:build|end)|use distinct voices|respect what each person knows|"
    r"never invent past events|scene direction|this is the last line|another listed speaker|"
    r"speaker name:|spoken line\b)",
    re.I,
)


_PROMPT_LEAK_TAIL_RE = re.compile(
    r"(?i)(?:\bwrite (?:only|exactly) (?:line|\d+|one|two|three|four|five|six)\b|"
    r"\beach speaker (?:picks up|answers)\b|\breply with (?:only|exactly|one)\b|"
    r"\bin the form ['\"]?speaker name|\blines so far:|\bscene direction \(private|"
    r"\bthis is the last line:).*$",
    re.S,
)

def _strip_prompt_echo(text):
    text = _PROMPT_LEAK_TAIL_RE.sub('', str(text or '')).strip()
    """A small model sometimes copies its instructions into the spoken line. Keep only the finished
    sentences before the copied text; a line left as a fragment is dropped (and the next one written)."""
    text = str(text or "")
    m = _PROMPT_ECHO.search(text)
    if not m:
        return text
    kept = text[:m.start()].rstrip(" ,;:-")
    parts = [p for p in re.split(r"(?<=[.!?])\s+", kept) if p]
    if parts and not re.search(r"[.!?][\"')]*$", parts[-1]):
        parts = parts[:-1]
    kept = " ".join(parts).strip()
    print(f"[LISTEN] Dropped copied instructions from a line: {text[m.start():m.start() + 60]!r}")
    return kept if len(kept.split()) >= 4 else ""


def _scene_direction(shared):
    if shared and _next_direction("recall", (True, False)):
        return ("Return to one unresolved question from this earlier exchange. What has a speaker "
                "reconsidered, and what consequence still troubles them? No recap. Claims remain claims. "
                "Earlier words: " + shared[:420])
    return _next_direction("social", (
        "Take a local custom or law. Who depends on it, and who pays for it? Give both sides a defensible reason.",
        "Let one speaker defend a duty and another name the personal price of keeping it.",
        "Use a local institution the speakers actually know. Contrast what it promises with what their work requires.",
        "Take a claim from local history. Let one speaker doubt its source and explain why the distinction matters today.",
        "Consider a choice between loyalty to a person and loyalty to a hold or faction. Leave a real cost either way.",
        "Ground a disagreement in what these people need to earn or protect. Let one concede a point without surrendering their belief.",
        "Pick a known local place. Explain why losing access to it would matter differently to each speaker.",
        "Use an established religious belief or tradition. Let one person find comfort where another finds an obligation.",
    ))


def _npc_scene_place(world_id, participants, active_cell):
    """Where the talking NPCs stand, told the way a local would: 'in the wilds northwest of Riverwood
    (a settlement), toward Bleak Falls Barrow (a ruin)'. Uses the NPCs' own positions from the pose feed (they
    stand still while talking, so it never goes stale) and the named map markers of the player's load order."""
    try:
        import math as _m
        lm_mod = _live_map_module() if "_live_map_module" in globals() else __import__("sentient_core.live_map", fromlist=["x"])
        paths = []
        try:
            paths.append(os.path.join(os.path.dirname(get_world_dir(world_id)), ".live_pose.json"))
        except Exception as dir_err:
            print(f"[AI CORE ERROR] Scene place: no world folder for {world_id}: {dir_err}")
        if "_LIVE_MAP_DATA" in globals():
            paths.append(os.path.join(str(globals()["_LIVE_MAP_DATA"]), "worlds", ".live_pose.json"))
        data = {}
        for pth in paths:
            if os.path.isfile(pth):
                data = lm_mod.read_pose(__import__("pathlib").Path(pth)) or {}
                if data:
                    break
        pose = data.get("pose") if isinstance(data.get("pose"), dict) else None
        if not pose or pose.get("interior"):
            return ""
        want_ids, want_names = set(), set()
        for p in participants or []:
            if not isinstance(p, dict):
                continue
            for k in ("raw_id", "id", "instance_id", "ref_id", "refId"):
                v = str(p.get(k) or "").split("#", 1)[0].strip().lower().replace("0x", "")
                if v:
                    want_ids.add(v.lstrip("0") or "0")
            for k in ("raw_name", "name"):
                v = str(p.get(k) or "").strip().lower()
                if v:
                    want_names.add(v)
        pts = []
        for a in data.get("actors") or []:
            if not isinstance(a, dict):
                continue
            aid = str(a.get("id") or "").lower().replace("0x", "").lstrip("0") or "0"
            if aid in want_ids or str(a.get("name") or "").strip().lower() in want_names:
                try:
                    pts.append((float(a["x"]), float(a["y"])))
                except (KeyError, TypeError, ValueError):
                    pass
        if not pts:
            pts = [(float(pose["x"]), float(pose["y"]))]
        x = sum(p[0] for p in pts) / len(pts)
        y = sum(p[1] for p in pts) / len(pts)
        lm = _live_map()
        wid = lm._world_for(pose) if hasattr(lm, "_world_for") else None
        marks = lm.markers(wid) if wid is not None else lm.markers()
        marks = sorted((m for m in marks if m.get("name")), key=lambda m: _m.hypot(m["x"] - x, m["y"] - y))
        if not marks:
            return ""

        def _kind(m):
            k = str(m.get("type") or "").strip().lower().replace("_", " ")
            return f" ({'an' if k[:1] in 'aeiou' else 'a'} {k})" if k else ""

        def _dir(m):
            ang = _m.degrees(_m.atan2(y - m["y"], x - m["x"]))  # +y is north in every Bethesda world
            names = ["east", "northeast", "north", "northwest", "west", "southwest", "south", "southeast"]
            return names[int(((ang + 22.5) % 360) // 45)]

        m1 = marks[0]
        d1 = _m.hypot(m1["x"] - x, m1["y"] - y)
        if d1 <= 2500:
            text = f"at {m1['name']}{_kind(m1)}"
        elif d1 <= 9000:
            text = f"just {_dir(m1)} of {m1['name']}{_kind(m1)}"
        elif d1 <= 30000:
            text = f"out in the open {_dir(m1)} of {m1['name']}{_kind(m1)}"
        else:
            text = f"in the wilds, a long way {_dir(m1)} of {m1['name']}{_kind(m1)}"
        if len(marks) > 1 and d1 > 2500:
            m2 = marks[1]
            if _m.hypot(m2["x"] - x, m2["y"] - y) <= max(9000, d1 * 1.6):
                text += f", toward {m2['name']}{_kind(m2)}"
        if m1["name"].lower() in str(active_cell or "").lower() and d1 <= 2500:
            return ""
        return text
    except Exception as _place_err:
        print(f"[AI CORE WARNING] NPC scene place failed: {_place_err}")
        return ""

_LE_CLOUD_RECENT = {}

def _le_known_structured_model(model):
    from sentient_core.free_only import is_openrouter_free_model
    return (str(LLM_CONFIG.get("provider") or "").casefold() == "openrouter" and
            is_openrouter_free_model(LLM_CONFIG.get("openrouter_model") or model))

def _le_public_role(base):
    """Only public faction/role evidence from the attested Skyrim index."""
    mind = _npc_mind.mind()
    db = mind._lore() if mind else None
    keys = mind._key_for(str(base).split("#", 1)[0]) if db else []
    if len(keys) != 1:
        return "occupation not established"
    row = db.execute("SELECT factions, class FROM npcs WHERE key=? AND creature=0", (keys[0],)).fetchone()
    if not row:
        return "occupation not established"
    fac = set(json.loads(row[0] or "[]"))
    if "Server" in fac: return "tavern server"
    if "BardSingerFaction" in fac or "JobBardFaction" in fac: return "bard"
    if "JobInnkeeperFaction" in fac: return "innkeeper"
    if "JobBlacksmithFaction" in fac: return "blacksmith"
    if "JobCourtWizardFaction" in fac: return "wizard"
    if "JobApothecaryFaction" in fac: return "apothecary"
    if "JobFarmerFaction" in fac: return "farmer"
    if "JobMinerFaction" in fac: return "miner"
    if "JobLumberjackFaction" in fac: return "lumberjack"
    if "JobMerchantFaction" in fac: return "merchant"
    # Generic GuardFaction and guard dialogue eligibility are mechanics, not a public appointment.
    # Aela carries GuardFaction despite her distinct authored identity; Sinmir's captain faction
    # also cannot prove a current rank or duty. Keep these unknown unless exact job evidence exists.
    return "occupation not established"

def _le_exact_role_target(request):
    target=request.get("target_data") or {}
    if not isinstance(target,dict):return None
    base=str(target.get("raw_id") or target.get("id") or "").split("#",1)[0].upper()
    ref=str(target.get("instance_id") or target.get("refId") or target.get("ref_id") or "").upper()
    if not (re.fullmatch(r"[0-9A-F]{8}",base) and re.fullmatch(r"[0-9A-F]{8}",ref) and
            base!="00000000" and ref!="00000000" and
            base==str(request.get("npc_id") or "").split("#",1)[0].upper() and
            ref==str(request.get("instance_id") or "").upper()):return None
    return base,ref,target


def _le_factual_occupation_reply(prompt,request):
    """Answer only exact, simple factual questions from the attested actor, never a fabricated current post."""
    question=" ".join(str(prompt or "").strip().casefold().rstrip("?!.").split())
    if not re.fullmatch(r"(?:what (?:work|job|profession|occupation|duty|duties|rank|title) (?:do you (?:do|have|hold)|is yours|is this)|what (?:is|are) your (?:work|job|profession|occupation|duty|duties|rank|title|current assignment)|what do you do)(?: (?:here|now|at present|for work|for a living))?|are you on duty(?: (?:here|now))?",question):return None
    exact=_le_exact_role_target(request)
    if not exact:return None
    base,ref,target=exact
    try:
        token=lore_check._attested_token();mind=_npc_mind.mind();db=mind._lore() if mind else None
        keys=mind._key_for(base) if db is not None else []
        row=db.execute("SELECT class FROM npcs WHERE key=? AND creature=0",(keys[0],)).fetchone() if len(keys)==1 else None
        if not row or lore_check._attested_token()!=token:return "I've nothing definite to tell you about my duties here."
        cls=str(row[0] or "").casefold();role=_le_public_role(base)
        if lore_check._attested_token()!=token:return "I've nothing definite to tell you about my duties here."
    except (RuntimeError,ValueError,sqlite3.Error):return "I've nothing definite to tell you about my duties here."
    if role=="wizard" or re.search(r"\b(?:mage|wizard|sorcerer|spellsword)\b",cls):lead="I know something of magic."
    elif role!="occupation not established":lead="I know the trade of "+("an " if role[0] in "aeiou" else "a ")+role+"."
    elif re.search(r"\b(?:soldier|guard|warrior|knight|legion|scout)\b",cls):lead="I know soldiering."
    else:lead=""
    title=re.match(r"^(commander|captain|jarl|thane|archmage|general|steward|guildmaster)\b",str(target.get("raw_name") or "").strip(),re.I)
    if title and re.search(r"\b(?:rank|title)\b",question):return "I am "+title.group(1).lower()+"."
    if not lead:return "I've nothing definite to tell you about my duties here."
    return lead+" As for an assignment here, I have nothing definite to tell you."


def _le_direct_role_claim_rejected(text, request):
    """Reject invented self-title/current duty or public occupation mismatches, not preferences or advice."""
    exact=_le_exact_role_target(request)
    native_label=str(exact[2].get("raw_name") or "") if exact else ""
    line=" ".join(str(text or "").casefold().replace("â€™","'").split())
    ranks=r"commander|captain|jarl|thane|archmage|high king|high queen|general|steward|guildmaster"
    rank=re.search(r"\b(?:i'm|i am|i have become|i've become|i serve as|now i am|just became|i was appointed)\s+(?:(?:the|a|an|new)\s+)*("+ranks+r")\b",line)
    if not rank:rank=re.search(r"(?:^|[.!?;]\s*)(?:(?:the|a|an|new)\s+)*("+ranks+r")\b(?:\s+of\s+(?:the\s+)?[a-z ]{1,50})?\s+(?:now|at present|these days)\b(?=\s*[,.;!?]|$)",line)
    if rank and not re.match(r"^"+re.escape(rank.group(1))+r"\b",native_label.casefold().strip()):return True
    role=_le_public_role(exact[0]) if exact else "occupation not established"
    jobs=r"innkeeper|tavern server|bard|blacksmith|smith|merchant|shopkeeper|guard|soldier|wizard|mage|apothecary|farmer|miner|lumberjack"
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+",line):
        if sentence.strip().endswith("?") or re.search(r"\b(?:would|could|might|should|if|unless)\b",sentence):continue
        claim=re.search(r"\b(?:i'm|i am|i work as|i serve as)\s+(?:(?:the|a|an|local)\s+)*("+jobs+r")\b",sentence)
        if claim:
            canonical={"smith":"blacksmith","shopkeeper":"merchant","mage":"wizard"}.get(claim.group(1),claim.group(1))
            if canonical!=role:return True
        if re.search(r"\b(?:i(?:'m| am) (?:currently |now )?(?:on duty|patrolling|standing watch|keeping watch|guarding)|i (?:currently |now )?(?:patrol|stand watch|keep watch|guard|watch) (?:this|the|here)|i (?:have been|was) assigned)\b",sentence):return True
    return False

def _le_unattested_incident(text):
    """Conservative semantic deny gate for unsupported time, incidents and schedules."""
    return bool(re.search(
        r"\b(?:this (?:morning|afternoon|evening)|last (?:night|week|month|year)|yesterday|earlier today|"
        r"every (?:night|morning|day)|(?:after|before) (?:the )?(?:morning|midday|afternoon|evening|night) (?:rush|crowd|service)|just got|just bought|just sold|just saw|just came in|just picked (?:that|this|it) up|"
        r"walked out|went unpaid|docked (?:a|my|your|his|her) .*?pay|"
        r"kitchen(?:'s| is) slow|customer .*? (?:left|walked|stole|owed)|"
        r"I(?:'ve| have) (?:docked|paid|sold|bought|seen|served|lost|met)|"
        r"we(?:'ve| have) (?:paid|sold|bought|seen|served|lost|met))\b", str(text), re.I))

def _le_unverified_service_claim(text, request=None):
    """LE native telemetry has no trusted current merchant stock, room availability or rate.
    Distinguish proposals/questions from assertions; an authored occupation is not a live catalog.
    Exact visible item telemetry can support a literal sight claim, never an inferred smell.
    """
    value = str(text or "").casefold()
    food = r"(?:food|drink|mead|ale|wine|beer|stew|soup|roast(?:ed)? (?:chicken|meat)|chicken|meat|bread|meal|cheese|fish|venison)"
    currency = r"(?:septims?|gold|drakes?|coins?)"
    amount = r"(?:\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty|hundred)"
    if re.search(r"\b(?:we do|i do|we have|i have)[^.!?]{0,35}[.!]\s*(?:a|the) (?:room|bed|drink|meal)\b",value):
        return True
    clauses = re.findall(r"[^.!?;\n]+[.!?;]?",value)
    for clause in clauses:
        clause = clause.strip()
        if not clause:continue
        if clause.endswith("?") and re.match(r"^(?:can|could|would|will|do|does|did|is|are|have|has|what|which|how|may)\b",clause):
            continue
        # Odour is not supplied by the native observation contract.
        if re.search(r"\b(?:smells? of|smell of|i smell|we smell|scent of|aroma of)\b.*?\b"+food+r"\b",clause):
            return True
        if re.search(r"\b(?:i see|i saw|i can see|we see|there(?:'s| is| are))\b.*?\b"+food+r"\b",clause):
            nearby=(request or {}).get("nearby_entities") or []
            visible=[str(a.get("name") or "").casefold().strip() for a in nearby if isinstance(a,dict) and
                     str(a.get("type") or "").casefold()=="item" and a.get("los_to_player") is True]
            if not any(len(name)>2 and re.search(r"(?<!\w)"+re.escape(name)+r"(?!\w)",clause) for name in visible):
                return True
        # A noun-list answer to a menu query asserts a live offering, even without "I have".
        if re.match(r"^(?:"+food+r")(?:\s*,|\s+and\s+|\s+or\s+)",clause) and not re.search(r"\bif\b[^.!?]{0,40}\b(?:stock|pantry|available|on hand|we have)\b",clause):
            return True
        # A co-present actor is not proof of standing behind furniture.
        if re.search(r"\b(?:behind|at|by|near) (?:the|my|our) (?:bar|counter|stove|kitchen|door|table)\b",clause) and re.search(r"\b(?:is|are|stands?|sits?|[a-z]+ behind the bar can)\b",clause):
            return True
        # An explicit possible bargain is not a statement of current tariff.
        proposed = bool(re.search(r"\b(?:would you (?:take|accept|consider)|could you (?:take|accept)|how about|i(?:'d| would) (?:offer|pay)|i can offer)\b",clause))
        if not proposed and re.search(r"\b"+amount+r"\s+"+currency+r"\b",clause):
            return True
        if re.search(r"\b(?:bed|room|rooms|lodging|beds)\b[^.!?]{0,40}\b(?:free|available|vacant|ready|left|empty)\b|"
                     r"\b(?:free|available|vacant|ready|empty)\s+(?:bed|room|rooms|beds)\b",clause):
            if not re.search(r"\b(?:if|whether)\b[^.!?]{0,40}\b(?:room|bed|lodging|vacan)\w*|\bif (?:one|any|there) (?:is|are) (?:available|free|vacant|left)\b",clause):
                return True
        # Neither occupation nor the presence of visitors proves occupancy or a booking pattern.
        if re.search(r"\b(?:rooms?|beds?|lodging)\b[^.!?]{0,40}\b(?:full|filled|booked|occupied|taken)\b|"
                     r"\b(?:travelers?|guests?|customers?|patrons?)\b[^.!?]{0,35}\b(?:keep filling|keep booking|keep taking|are filling|have filled)\b",clause):
            if not re.search(r"\b(?:if|whether|might|could|would)\b",clause):return True
        # Availability conditional on stock is allowed; consent/payment alone is not proof.
        stock_conditional=bool(re.search(r"\b(?:if|whether)\b[^.!?]{0,60}\b(?:stock|pantry|supplies|ingredients|have|available|left)\b",clause))
        if not stock_conditional:
            if re.search(r"\b(?:you can order|we have|i have|we've got|i've got|i serve|we serve|i can (?:bring|make|serve|offer)|"
                         r"we can (?:bring|make|serve|offer)|i'll bring|on (?:my|our|the) menu|"
                         r"my menu|our menu)\b[^.!?]*"+food+r"\b",clause):
                return True
            if re.search(r"\b(?:we do[, ]|we have[, ]|i have[, ])[^.!?]*\b(?:room|bed|lodging)\b",clause):
                return True
            if re.search(r"\b(?:serve what i brew|hunters bring in|brew (?:my|our) own|bring .*?(?:warm|hot).*?to eat)\b",clause):
                return True
            if re.search(r"\b(?:menu)\b",clause) and not re.search(r"\b(?:what|which|whether|ask|could|would)\b",clause):
                return True
    return False

def _le_positive_affordance(role, place, *, auto=False, peer_roles=()):
    """Positive conversational affordance, not invented world-state facts."""
    setting=str(place or "the observed place")
    roles={str(x or "").casefold() for x in (role,*peer_roles)}
    if auto and ("innkeeper" in roles or "tavern server" in roles):
        return ("At "+setting+", newcomer asks locals about guest etiquette or hospitality. Innkeeper offers a principle; server adds a practical disagreement; traveler reacts. "
                "Use different opinions and a concrete consequence. This is not a sale or reservation: no price, free bed, menu, or sensory claim. A future stock check is fine.")
    if role=="innkeeper" or role=="tavern server":
        return ("At "+setting+", your occupation supports talking about shelter, hospitality and service, not a confirmed menu or bed. "
                "If asked what they can order, ask whether the traveler wants a bite, a drink or a place to rest, "
                "offer to check what is on hand, or direct them to a co-present server by name without assigning a position. "
                "Be useful rather than listing items. If they want a particular item or room, ask what matters to them and check availability first. "
                "A pointed personal opinion or practical condition is welcome.")
    if auto:
        return ("At "+setting+", let the traveler ask each local about a practical choice related to their verified occupations, "
                "then let them disagree or offer different preferences. Keep concrete goals, opinions and questions; do not invent a past event or transaction.")
    return ("At "+setting+", answer from your verified role, ask a specific question or suggest a practical next step. "
            "Give a personal opinion or conditional possibility where world state is unknown; do not invent a fact to sound helpful.")

def _le_live_cast(participants, nearby):
    """Batch ties each selected actor to exactly one current native base/ref pair."""
    cast=[]
    for p in participants:
        base=str(p.get("raw_id") or p.get("id") or "").split("#",1)[0].upper()
        ref=str(p.get("instance_id") or p.get("refId") or p.get("ref_id") or "").upper()
        if not all(re.fullmatch(r"[0-9A-F]{8}",x) and x!="00000000" for x in (base,ref)):
            raise ValueError("missing exact native actor identity")
        matches=[a for a in nearby if isinstance(a,dict) and
                 str(a.get("id") or "").split("#",1)[0].upper()==base and
                 str(a.get("instance_id") or a.get("refId") or "").upper()==ref and
                 not (a.get("isDead") or a.get("is_dead")) and
                 str(a.get("type") or a.get("entity_type") or "").casefold()=="npc"]
        if len(matches)!=1 or not p.get("name"):
            raise ValueError("absent or ambiguous live NPC reference")
        cast.append({**p,"wire":ref,"base":base,"role":_le_public_role(base)})
    if len({p["wire"] for p in cast})!=len(cast):
        raise ValueError("duplicate native NPC reference")
    return cast

_LE_HUD_RECEIPTS = {}
_LE_HUD_LOCK = threading.RLock()


def _le_register_hud_rows(world_id, rows, mode, cast):
    import uuid
    token=uuid.uuid4().hex
    if not rows or len(rows)>12 or any(not isinstance(row.get("speaker_id"),str) or not row.get("text") for row in rows):
        raise ValueError("invalid HUD receipt rows")
    actors=tuple(dict.fromkeys(str(a.get("id") or a.get("base") or "") for a in cast if a.get("id") or a.get("base")))
    stored=tuple((row["speaker_id"].casefold(),str(row["speaker"]),str(row["text"])) for row in rows)
    now=time.monotonic()
    with _LE_HUD_LOCK:
        for old,entry in list(_LE_HUD_RECEIPTS.items()):
            if now-entry[0]>=600:_LE_HUD_RECEIPTS.pop(old,None)
        while len(_LE_HUD_RECEIPTS)>=64:_LE_HUD_RECEIPTS.pop(next(iter(_LE_HUD_RECEIPTS)))
        _LE_HUD_RECEIPTS[token]=(now,str(world_id),mode,actors,stored,0)
    for index,row in enumerate(rows):
        row["hud_batch_id"]=token;row["hud_index"]=index
    return token


def _le_accept_hud_receipt(request):
    token=request.get("hud_batch_id");index=request.get("hud_index");speaker=request.get("speaker_id")
    if not isinstance(token,str) or type(index) is not int or not isinstance(speaker,str) or str(request.get("engine") or "").casefold()!=PROFILE.engine_tag:
        return False
    with _LE_HUD_LOCK:
        entry=_LE_HUD_RECEIPTS.get(token)
        if not entry:return False
        at,world,mode,actors,rows,next_index=entry
        if time.monotonic()-at>=600:
            _LE_HUD_RECEIPTS.pop(token,None);return False
        if request.get("world_id")!=world or index!=next_index or not 0<=index<len(rows) or rows[index][0]!=speaker.casefold():return False
        if index+1==len(rows):_LE_HUD_RECEIPTS.pop(token,None)
        else:_LE_HUD_RECEIPTS[token]=(at,world,mode,actors,rows,index+1)
    # Actual HUD acknowledgement is evidence of spoken words, not world facts.
    print(f"[LE HUD ACK] {mode} {index+1}/{len(rows)} accepted for {speaker}")
    return True


def _le_cloud_role_batch(invoke, expected, clean, recent, user):
    """All exact JSON role turns pass before voice/output; no provider downgrade."""
    keys=[key for key,_ in expected]
    schema={"type":"object","properties":{k:{"type":"string"} for k in keys},
            "required":keys,"additionalProperties":False}
    def unique(pairs):
        out={}
        for k,v in pairs:
            if k in out:raise ValueError("duplicate role key")
            out[k]=v
        return out
    reason=""
    for _ in range(2):
        raw=invoke(user+("\nRejected: "+reason if reason else ""),schema)
        try:
            obj=json.loads(raw,object_pairs_hook=unique)
            if not isinstance(obj,dict) or set(obj)!=set(keys):raise ValueError("wrong role set")
            rows=[];seen=list(recent)
            for key,a in expected:
                text=obj[key]
                if not isinstance(text,str) or not text.strip() or len(text)>320 or any(c in text for c in "[]{}\r\n"):
                    raise ValueError("malformed speech")
                if _le_unattested_incident(text):raise ValueError("unsupported recent incident or schedule")
                if _le_unverified_service_claim(text):raise ValueError("unverified stock, tariff, room or sensory claim")
                if re.search(r"\b(?:I|we)\s+(?:just|already)\s+(?:paid|gave|transferred|completed|unlocked)\b",text,re.I):
                    raise ValueError("unverified completed action")
                if re.search(r"^\s*"+re.escape(a["name"])+r"\s*[,!:]",text,re.I):
                    raise ValueError("self-addressed name")
                if any(re.findall(r"[\w']+",text.casefold())==re.findall(r"[\w']+",x.casefold()) for x in seen):
                    raise ValueError("repeated line")
                checked=clean(text,a)
                if not checked or " ".join(checked.split())!=" ".join(text.split()):
                    raise ValueError("line rejected by lore verifier")
                rows.append({"speaker":a["name"],"speaker_id":a["wire"],"wire_speaker_id":a["wire"],"text":text.strip()})
                seen.append(text)
            return rows
        except (ValueError,TypeError) as exc:
            reason=str(exc)
    raise ValueError("structured scene rejected: "+reason)

def _le_cloud_voice_rows(rows, cast, request):
    if not request.get("voice_enabled",True) or not sentient_voice.VOICE_CONFIG.get("tts_enabled",False):
        return
    by_ref={a["wire"]:a for a in cast}
    for i,row in enumerate(rows):
        a=by_ref[row["speaker_id"]]
        try:
            audio=sentient_voice.generate_npc_speech(text=row["text"],npc_name=a["name"],
                race=a.get("race") or "",gender=a.get("gender") or "",
                voice_type=a.get("voice_type") or a.get("voiceType"),npc_id=a["base"],
                req_id=f"{request.get('request_id','')}_cloud{i}")
            if audio:
                row["audio_file"]=audio
                dur=sentient_voice.get_audio_duration_seconds(audio)
                if dur:row["audio_duration"]=dur
        except Exception as exc:
            print(f"[LE CLOUD VOICE] opt-in voice unavailable: {exc}")

def _le_listen_beat(cast, place):
    """Construct a concrete NPC-only conversation assignment without invented events."""
    roles={str(a.get("role") or "").casefold() for a in cast}
    if "innkeeper" in roles and "tavern server" in roles:
        return ("Topic: what makes good hospitality when a guest is difficult. In turn one, ask the other NPC a specific "
                "hypothetical question about patience versus protecting peace. The next NPC gives a contrasting opinion; "
                "then each explores a practical consequence and the final two turns agree on a future principle or respectfully differ. "
                "Start with a question, not a statement of duties. No actual customers, events, opening hours, daily schedules, "
                "room availability, positions or prices. Hypothetical guests stay hypothetical. Do not describe your work routine; debate values.")
    return ("Topic: choose one practical principle both verified roles could disagree about. Start with a real question to the "
            "other NPC, then a differing opinion, a hypothetical consequence, and a future choice. Avoid recounting duties, "
            "actual opening hours or daily schedules, specific past events, and invented people. Keep each turn responsive to the last.")

def _le_trade_affordance(text, request):
    """Factual target item possession can inform discussion, never quote an invented value."""
    if not re.search(r"\b(?:spare|sell|buy|trade|give|offer|part with|borrow|have)\b",str(text),re.I):
        return ""
    target=(request or {}).get("target_data") or {}
    inv=target.get("inventory")
    if not isinstance(inv,list):return ""
    asked=str(text).casefold()
    matched=[]
    for row in inv:
        if not isinstance(row,dict):continue
        name=str(row.get("name") or "").strip()
        if len(name)<3 or not re.search(r"(?<!\w)"+re.escape(name.casefold())+r"(?!\w)",asked):continue
        _,offer,errors=actions.validate_trade_proposals([], [{"id":row.get("formId"),"count":1}],request)
        if not errors and len(offer)==1:matched.append((name,offer[0]["id"]))
    if len(matched)!=1:return ""
    name,form=matched[0]
    return ("Exact currently reported possession: "+name+" (item "+form+", at least one). "
            "Nothing establishes when it was obtained, its value, or whether it is the only one. "
            "You may decline in character simply because you prefer to keep it, or ask whether the player wants to negotiate. "
            "If you are willing to give it, make a conditional offer only; do not invent a numerical price or say a transfer happened. "
            "An exact item tag is only a proposal, never an executed transaction.")

def _le_role_scene(api_key, model, world_id, request, participants, nearby, place, perception, is_radiant):
    try:
        cast=_le_live_cast(participants,nearby)
        if not 2<=len(cast)<=5 or not place:raise ValueError("insufficient exact present cast/place")
        token=lore_check._attested_token()
        expected=[(chr(65+i%len(cast))+str(i//len(cast)+1),cast[i%len(cast)]) for i in range(2*len(cast))]
        cache=(world_id,place,tuple(a["wire"] for a in cast))
        recent=_LE_CLOUD_RECENT.get(cache,())
        user=("Place: "+place+"; roles: "+"; ".join(f"{chr(65+i)}={a['name']} ({a['role']})" for i,a in enumerate(cast))+
              ". "+_le_listen_beat(cast,place)+" "
              "No invented visits, debts, meals, customers, family, crimes, relationships, injuries, schedules, prior incidents, current inventory/services, or completed actions. "
              "Do not assert a recent occurrence or third-party routine. Speak to one another, not the player. Hypotheticals stay hypothetical. "
              "Exact JSON keys: "+", ".join(k for k,_ in expected)+". Previous words, not confirmed incidents: "+" | ".join(recent[-6:]))
        def stopped():return game_ipc.stream_broken() or (is_radiant and background_should_wait())
        def invoke(text,schema):
            if stopped():raise StreamStopped()
            return call_gemini_api(api_key,model,f"Skyrim Fourth Era. Exactly {len(expected)} brief natural lines from exact present actors only, two rounds with every selected actor in order.",
                     [{"role":"user","text":text}],max_tokens=max(900,180*len(expected)), response_mime_type="application/json",response_schema=schema,should_stop=stopped)
        rows=_le_cloud_role_batch(invoke,expected,lambda x,a:lore_check.validate(x,a["name"],world_id,request,place),recent,user)
        if stopped() or lore_check._attested_token()!=token:raise ValueError("scene canceled or lore changed")
        _le_cloud_voice_rows(rows,cast,request)
        if stopped() or lore_check._attested_token()!=token:raise ValueError("scene canceled before delivery")
        if len(_LE_CLOUD_RECENT)>=64:_LE_CLOUD_RECENT.pop(next(iter(_LE_CLOUD_RECENT)),None)
        _LE_CLOUD_RECENT[cache]=tuple(x["text"] for x in rows)
        batch_id=_le_register_hud_rows(world_id, rows, "listen", cast)
        return json.dumps({"status":"ok","done":True,"hud_batch_id":batch_id,"reply":"\n".join(f"{x['speaker']}: {x['text']}" for x in rows),
            "lines":rows,"sentences":rows,"subtitle":{"speaker":rows[0]["speaker"],"text":rows[0]["text"]},
            "mode":"radiant" if is_radiant else "eavesdrop","scene_action":"continue" if request.get("is_continue") else "new_scene",
            "scene_round":int(request.get("scene_round") or 1),"scene_complete":True,"active_speaker_ids":[a["wire"] for a in cast],
            "player_is_participant":False,"player_has_los":perception.get("any_los",False),"player_detected":perception.get("any_detected",False),
            "player_can_be_included":perception.get("player_can_be_included",False),"player_recently_detected":perception.get("recently_detected",False),
            "recent_witnesses":perception.get("recent_witnesses",[])})
    except (ValueError,RuntimeError) as exc:
        print(f"[LE CLOUD LISTEN] {exc}");return json.dumps({"status":"error","done":True,"error":str(exc)})

def _le_role_bark(api_key,model,world_id,request,actor,nearby,place,mode):
    try:
        cast=_le_live_cast([actor],nearby);a=cast[0]
        token=lore_check._attested_token(); cache=(world_id,place,(a["wire"],))
        recent=_LE_CLOUD_RECENT.get(cache,())
        user=(f"Exact speaker {a['name']}, public role {a['role']}, observed place {place}, mode {mode}. "
              "Two connected short lines: an opinion about the work or place and a practical intention. No invented historical incidents, current occupancy, daily schedules, merchandise, family or events. "
              "If self, address no listener. Return exact JSON B1,B2, each spoken words. Previous words: "+" | ".join(recent))
        def invoke(text,schema):
            if game_ipc.stream_broken():raise StreamStopped()
            return call_gemini_api(api_key,model,"Skyrim Fourth Era. Exact present speaker, role and place only.",
                [{"role":"user","text":text}],max_tokens=1200,response_mime_type="application/json",response_schema=schema,should_stop=game_ipc.stream_broken)
        rows=_le_cloud_role_batch(invoke,[("B1",a),("B2",a)],lambda x,a:lore_check.validate(x,a["name"],world_id,request,place),recent,user)
        if game_ipc.stream_broken() or lore_check._attested_token()!=token:raise ValueError("bark canceled or lore changed")
        _le_cloud_voice_rows(rows,cast,request)
        if game_ipc.stream_broken() or lore_check._attested_token()!=token:raise ValueError("bark canceled before delivery")
        if len(_LE_CLOUD_RECENT)>=64:_LE_CLOUD_RECENT.pop(next(iter(_LE_CLOUD_RECENT)),None)
        _LE_CLOUD_RECENT[cache]=tuple(x["text"] for x in rows)
        batch_id=_le_register_hud_rows(world_id, rows, "bark", cast)
        return json.dumps({"done":True,"status":"ok","hud_batch_id":batch_id,"bark":True,"bark_mode":mode,"speaker":a["name"],"speaker_id":a["wire"],
            "display_name":a["name"],"reply":" ".join(x["text"] for x in rows),"sentences":rows,
            "subtitle":{"speaker":a["name"],"text":rows[0]["text"]}})
    except (ValueError,RuntimeError) as exc:
        print(f"[LE CLOUD BARK] {exc}");return json.dumps({"status":"error","done":True,"error":str(exc)})

def handle_listen_to_conversation(api_key, model_name, world_id, request_data, *, is_radiant=False):
    participants = [
        p for p in (request_data.get("participants", []) or [])
        if isinstance(p, dict) and str(p.get("id") or "").lower() != "player"
    ]
    if len(participants)>5:
        return json.dumps({"status":"error","done":True,"error":"Listen cast exceeds five eligible NPCs"})
    raw_candidate_groups = request_data.get("candidate_groups")
    has_valid_candidate_group = isinstance(raw_candidate_groups, list) and any(
        isinstance(g, list) and sum(1 for p in g if isinstance(p, dict) and str(p.get("id") or "").lower() != "player") >= 2
        for g in raw_candidate_groups
    )
    print(f"[LISTEN TIMING] request in: {len(participants)} NPC(s), radiant={is_radiant}")
    if is_radiant and len(participants) < 2 and not has_valid_candidate_group:
        return json.dumps({"status": "skipped", "reason": "need_at_least_two"})
    if is_radiant and background_should_wait():
        return json.dumps({"status": "skipped", "reason": "player_busy"})
    acquired_radiant = False
    if is_radiant:
        acquired_radiant = _radiant_lock.acquire(blocking=False)
        if not acquired_radiant:
            return json.dumps({"status": "skipped", "reason": "already_running"})

    try:
        record_sightings_from_payload(world_id, request_data)
        active_cell = request_data.get("active_cell") or "the area"
        _scene_spot = _npc_scene_place(world_id, participants, active_cell)
        if _scene_spot:
            active_cell = f"{active_cell}, {_scene_spot}" if active_cell and active_cell != "the area" else _scene_spot
            request_data = {**request_data, "active_cell": active_cell}
        participants = [_resolve_actor_dict(world_id, p) for p in participants]
        if isinstance(raw_candidate_groups, list):
            raw_candidate_groups = [
                [_resolve_actor_dict(world_id, p) for p in grp if isinstance(p, dict)]
                for grp in raw_candidate_groups
                if isinstance(grp, list)
            ]
        raw_nearby = request_data.get("nearby_entities") or []
        nearby_entities = [
            _resolve_actor_dict(world_id, ent) if isinstance(ent, dict) else ent
            for ent in raw_nearby
        ]
        resolved_request_data = dict(request_data)
        resolved_request_data["participants"] = participants
        resolved_request_data["nearby_entities"] = nearby_entities
        if raw_candidate_groups is not None:
            resolved_request_data["candidate_groups"] = raw_candidate_groups

        raw_is_continue = (not is_radiant) and (str(request_data.get("is_continue") or "").strip().lower() == "true")
        try:
            raw_scene_round = int(request_data.get("scene_round") or 1)
        except (TypeError, ValueError):
            raw_scene_round = 1
        previous_participants = request_data.get("previous_participants")

        combat_speech = bool(request_data.get("combat_speech"))
        roster = tuple(sorted(str(p.get("instance_id") or p.get("id")) for p in participants))
        battle_key = (world_id, request_data.get("encounter_id"), roster)
        if len(_encounters) > 64:
            _encounters.pop(next(iter(_encounters)), None)
        encounter = _encounters.get(battle_key, {}) if combat_speech else {}
        if time.monotonic() - encounter.get("at", 0) > 90:
            encounter = {}
        listen_mem = _read_listen_scene(world_id, active_cell, participants, raw_is_continue and not combat_speech)
        initial_perception = _evaluate_listen_player_perception(participants, resolved_request_data, world_id)
        initial_perception = _presence_listen(initial_perception, participants, resolved_request_data)  # npc-engine: smart presence radius
        if _le_known_structured_model(model_name) and not combat_speech:
            return _le_role_scene(api_key, model_name, world_id, request_data, participants,
                                  raw_nearby, active_cell, initial_perception, is_radiant)

        dm_weather = str(request_data.get("weather") or "").strip()
        dm_game_time = str(request_data.get("game_time") or "").strip()
        if not dm_weather or not dm_game_time:
            try:
                env_p = os.path.join(get_world_dir(world_id), "environment.json")
                if os.path.exists(env_p):
                    with open(env_p, "r", encoding="utf-8", errors="ignore") as ef:
                        ed = json.load(ef)
                        if isinstance(ed, dict):
                            if not dm_weather:
                                dm_weather = str(ed.get("weather") or (ed.get("world") or {}).get("weather") or "").strip()
                            if not dm_game_time:
                                dm_game_time = str(ed.get("game_time") or ed.get("time") or (ed.get("world") or {}).get("time") or "").strip()
            except Exception:
                pass

        has_dm_casting_context = (
            ("candidate_groups" in request_data)
            or ("scene_round" in request_data)
            or ("previous_participants" in request_data)
            or ("is_continue" in request_data)
            or bool(nearby_entities)
            or bool(listen_mem.get("short_term"))
            or bool(request_data.get("dm_direct"))
        )

        def _dm_llm_call(dm_sys: str, dm_prompt: str) -> str:
            return call_gemini_single_prompt(
                api_key,
                model_name,
                dm_prompt,
                max_tokens=110,
                system_instruction=dm_sys,
                response_mime_type="application/json",
                should_stop=background_should_wait if is_radiant else None,
            )

        def _dm_director_call(dm_sys: str, dm_prompt: str) -> str:
            # The AI DM directing the scene: stakes, wants and beat need more room than casting does.
            return call_gemini_single_prompt(
                api_key,
                model_name,
                dm_prompt,
                max_tokens=300,
                system_instruction=dm_sys,
                response_mime_type="application/json",
                should_stop=background_should_wait if is_radiant else None,
            )

        try:
            dm_scene = {"mode": "conversation", "participants": participants,
                        "scene_action": "continue" if encounter else "new_scene",
                        "is_continue": bool(encounter), "scene_round": encounter.get("round", 0) + 1,
                        "dm_beat": "React to changes in the same fight."} if combat_speech else dm_director.direct_listen_scene(
                world_id,
                participants,
                # The native director already picked this pair. Avoid a second model round trip.
                llm_call=_dm_llm_call if has_dm_casting_context and not (
                    len(participants) == 2 and len(raw_candidate_groups or []) == 1
                    and not raw_is_continue and not request_data.get("dm_direct")
                ) else None,
                candidate_groups=raw_candidate_groups,
                nearby_entities=nearby_entities,
                previous_participants=previous_participants,
                recent_transcript=listen_mem.get("short_term") or [],
                active_cell=active_cell,
                weather=dm_weather,
                game_time=dm_game_time,
                is_continue=raw_is_continue,
                scene_round=raw_scene_round,
                is_radiant=is_radiant,
                player_can_be_included=initial_perception["player_can_be_included"],
                recently_detected_by=initial_perception.get("recent_witnesses") or [],
                canon_lookup=lambda aid, aname: prompt_generator.get_canonical_npc_lore(str(aid or "").split("#", 1)[0], aname),
                public_facts=dialogue_context.public_world_state(request_data.get("player_data"), active_cell),
            )
        except StreamStopped:
            print("[AI CORE RADIANT] Yielded DM scene casting to player conversation.")
            return json.dumps({"status": "skipped", "reason": "yielded_to_player"})

        if dm_scene.get("mode") == "error" or dm_scene.get("error"):
            err_msg = str(dm_scene.get("error") or "Scene director failed to plan nearby conversation.")
            return json.dumps({
                "status": "error",
                "done": True,
                "error": err_msg,
                "reason": "dm_director_failed",
            })

        if dm_scene.get("mode") == "bark" and not is_radiant:
            bark_actor = dm_scene.get("bark_actor") if isinstance(dm_scene.get("bark_actor"), dict) else {}
            bark_actor = _resolve_actor_dict(world_id, bark_actor)
            bark_npc_id = str(bark_actor.get("id") or bark_actor.get("npc_id") or "").strip()
            bark_npc_name = str(bark_actor.get("name") or bark_npc_id).strip()
            bark_los = bark_actor.get("los_to_player")
            bark_det = bark_actor.get("detected_player")
            bark_dist = bark_actor.get("distance_to_player")
            if bark_dist is None:
                bark_dist = bark_actor.get("distance")
            try:
                bark_dist_num = float(bark_dist) if bark_dist is not None else 9999.0
            except (TypeError, ValueError):
                bark_dist_num = 9999.0
            bark_mode = "pass_by" if (bark_los is True and bark_det is True and bark_dist_num <= 450.0) else "self"
            bark_req = {
                "command": "ambient_bark",
                "request_id": request_data.get("request_id") or f"dm_bark_{int(time.time() * 1000)}",
                "npc_id": bark_npc_id,
                "npc": bark_npc_name,
                "instance_id": bark_actor.get("instance_id") or "",
                "entity_type": bark_actor.get("type") or "NPC",
                "target_data": dict(bark_actor),
                "force_immediate": True,
                "_from_interactive_listen": True,
                "los_to_player": bark_los,
                "detected_player": bark_det,
                "distance_to_player": bark_dist,
                "bark_mode": bark_mode,
                "dm_cue": dm_scene.get("dm_beat") or "",
                "player_data": request_data.get("player_data") or {},
                "nearby_entities": nearby_entities,
                "active_cell": active_cell,
                "weather": dm_weather,
                "game_time": dm_game_time,
                "voice_enabled": request_data.get("voice_enabled", True),
            }
            bark_raw = handle_ambient_bark(api_key, model_name, world_id, bark_req)
            try:
                bark_res = json.loads(bark_raw)
            except Exception:
                bark_res = {}
            if isinstance(bark_res, dict) and bark_res.get("status") == "ok":
                print(
                    f"[AI CORE DM SCENE] action=bark round=0 cast=[{bark_npc_name}] "
                    f"source={dm_scene.get('dm_source', 'deterministic')}"
                )
                bark_res["scene_action"] = "bark"
                bark_res["scene_round"] = 0
                bark_res["active_speaker_ids"] = []
                return json.dumps(bark_res, ensure_ascii=False)
            # If bark was skipped (e.g. disabled), fall back gracefully to a fresh conversation scene
            fallback_cast = dm_scene.get("fallback_participants") or participants
            if not fallback_cast:
                return bark_raw
            dm_scene = {
                "mode": "conversation",
                "scene_action": "new_scene",
                "participants": list(fallback_cast)[:5],
                "bark_actor": None,
                "is_continue": False,
                "scene_round": 1,
                "dm_beat": dm_scene.get("dm_beat") or "",
                "dm_source": dm_scene.get("dm_source", "deterministic"),
            }

        participants = list(dm_scene.get("participants") or participants)[:5]
        effective_is_continue = bool(dm_scene.get("is_continue", False))
        # Casting can change the group. Never forward prior actors' transcript to
        # a newly cast group or a different cell.
        if not combat_speech:
            listen_mem = _read_listen_scene(world_id, active_cell, participants, effective_is_continue and raw_is_continue)
        effective_scene_action = str(dm_scene.get("scene_action") or ("continue" if effective_is_continue else "new_scene"))
        effective_scene_round = int(dm_scene.get("scene_round") or 1)
        dm_beat = str(dm_scene.get("dm_beat") or "").strip()

        npc_names = []
        npc_ids = []
        participant_sheets = []
        evidence = []
        recent_lines = list(encounter.get("recent", []))
        battle_facts = [active_cell]
        heard_by = {}
        rel_entries = []
        participant_by_key = {}

        for p_obj in participants:
            p_id = p_obj.get("id")
            name = p_obj.get("name") or p_id
            p_type = p_obj.get("type", "NPC")
            canon_id = str(p_obj.get("raw_id") or str(p_id or "").split("#", 1)[0])
            canon_name = str(p_obj.get("raw_name") or name or "")
            canon = prompt_generator.get_canonical_npc_lore(canon_id, canon_name) or {}
            race = p_obj.get("race") or canon.get("race") or "Unknown"
            gender = p_obj.get("gender") or canon.get("gender") or "Unknown"
            class_name = p_obj.get("class") or canon.get("class") or "Unknown"
            faction = p_obj.get("faction") or canon.get("faction") or "None"
            level = p_obj.get("level", 1)

            # Backfill canonical race/gender onto participant dict for accurate cloned voice routing
            if not p_obj.get("race") and race != "Unknown":
                p_obj["race"] = race
            if not p_obj.get("gender") and gender != "Unknown":
                p_obj["gender"] = gender

            if p_id:
                npc_ids.append(p_id)
                npc_names.append(name)
                participant_by_key[str(p_id).lower()] = p_obj
                if name:
                    participant_by_key[str(name).lower()] = p_obj
                p_mem = load_memory(world_id, p_id)
                for memory in reversed((p_mem.get("short_term") or [])[-12:]):
                    text = str(memory.get("text") or "") if isinstance(memory, dict) else ""
                    if text.startswith("Conversed") and "(Overheard discussion)" in text:
                        exchange = text.partition("\n")[2].strip()
                        if exchange:
                            heard_by.setdefault(exchange, set()).add(p_id)
                sheet = f"### {name} ({p_type})\n- **Race/Gender/Class**: {race} {gender}, {class_name} (Lv {level})"
                if faction and faction != "None":
                    sheet += f" | **Faction**: {faction}"
                sheet += "\n"
                if canon.get("home_details"):
                    sheet += f"- **Identity & Role**: {canon['home_details']}\n"
                elif canon.get("residence"):
                    sheet += f"- **Residence**: {canon['residence']}\n"
                if canon.get("services"):
                    svcs = canon["services"]
                    svc_str = ", ".join(svcs) if isinstance(svcs, list) else str(svcs)
                    if svc_str:
                        sheet += f"- **Services**: {svc_str}\n"
                if canon.get("canon_facts"):
                    facts = canon["canon_facts"]
                    if isinstance(facts, list):
                        facts_str = " | ".join(str(x) for x in facts[:3] if x)
                    else:
                        facts_str = str(facts)[:240]
                    if facts_str:
                        sheet += f"- **Canon Knowledge**: {facts_str}\n"
                if canon.get("neighborhood_matrix"):
                    rel_entries.append(f"- {name}: {canon['neighborhood_matrix']}")
                if len(participants) == 1:
                    if p_mem.get("permanent_entries"):
                        sheet += "- **Permanent Memories**: " + " | ".join(str(x)[:140] for x in p_mem["permanent_entries"][-4:]) + "\n"
                    _others = [str(o.get("name") or "") for o in participants if o is not p_obj]
                    _recent_text = [str(m.get("text") or "") for m in (p_mem.get("short_term") or [])[-4:] if isinstance(m, dict)]
                    _remembered = heard_memory.recall(world_id, p_id, names=_others, place=active_cell, exclude=_recent_text)
                    if _remembered:
                        sheet += "- **Remembers hearing (word for word)**: " + " | ".join(x[:200] for x in _remembered) + "\n"
                    if p_mem.get("short_term"):
                        sheet += "- **Recent Memories**:\n"
                        for m in p_mem["short_term"][-4:]:
                            if isinstance(m, dict):
                                sheet += f"  - {m.get('role', 'memory')}: {str(m.get('text', ''))[:200]}\n"
                            else:
                                sheet += f"  - {str(m)[:200]}\n"
                    if p_mem.get("long_term_summary"):
                        sheet += f"- **History**: {str(p_mem['long_term_summary'])[:320]}\n"
                participant_sheets.append(sheet)
                if combat_speech:
                    for m in (p_mem.get("short_term") or [])[-10:]:
                        if isinstance(m, dict):
                            for line in str(m.get("text") or "").splitlines():
                                if ": " in line and not line.startswith("Conversed"):
                                    recent_lines.append(line.split(": ", 1)[1])
                    battle_facts.extend([str(name), str(faction), str(canon.get("home_details") or "")])
                if not combat_speech and len(participants) == 1 and len(evidence) < 2 and str(p_type).lower() != "creature":
                    fact = _npc_mind.safe(_local_evidence, canon_id, name, p_obj, active_cell, default="")
                    if fact and fact not in evidence:
                        evidence.append(fact)

        print(
            f"[AI CORE DM SCENE] action={effective_scene_action} round={effective_scene_round} "
            f"cast={npc_names} source={dm_scene.get('dm_source', 'deterministic')}"
        )

        perception = _evaluate_listen_player_perception(participants, resolved_request_data, world_id)
        perception = _presence_listen(perception, participants, resolved_request_data)  # npc-engine: smart presence radius
        stealth_context = perception["stealth_context"]
        player_can_be_included = perception["player_can_be_included"]
        recent_witnesses = perception.get("recent_witnesses") or []

        player_utterance = str(request_data.get("player_utterance") or "").strip()
        is_continue = effective_is_continue or bool(player_utterance)
        _world_plan = None  # world-engine: the world decides what this group talks about (fights keep their path)
        if not combat_speech:  # the AI DM directs (ported from Skyrim SE 2026-12-14): the world supplies the truth, the DM decides
            _presence_now = (perception or {}).get("presence") or ""
            try:
                _w_options = _world.scene_options(world_id, participants, request_data, _presence_now,
                                                  player_text=player_utterance, is_continue=is_continue,
                                                  place=active_cell,
                                                  quotes=_world.quotes_for(world_id, participants, active_cell))
            except Exception as _w_err:
                _world.we.log_error("world scene options", _w_err)
                return json.dumps({"status": "error", "done": True, "error": f"World Engine: {_w_err}",
                                   "reason": "world_engine_failed"})
            _dm_earlier = list(recent_lines) + _world_scene_history(listen_mem, is_continue)
            try:
                _dm_call = dm_director.direct_scene(
                    world_id, participants, _w_options, llm_call=_dm_director_call, active_cell=active_cell,
                    weather=_world.we.scene_weather(dm_weather, request_data.get("_scene_interior")), game_time=dm_game_time, presence=_presence_now, player_line=player_utterance,
                    recent_lines=_dm_earlier,
                    canon_lookup=lambda aid, aname: prompt_generator.get_canonical_npc_lore(aid, aname),
                    public_facts=dialogue_context.public_world_state(request_data.get("player_data"), active_cell),
                    casting_beat=dm_beat)
            except StreamStopped:
                print("[AI CORE RADIANT] Yielded the DM's scene direction to player conversation.")
                return json.dumps({"status": "skipped", "reason": "yielded_to_player"})
            if _dm_call.get("error"):
                print(f"[AI CORE DM] {_dm_call['error']}; the scene continues on the world's own topic")
                _dm_call = {"choice": None, "direction": [], "story": None, "beat": ""}
            try:
                _world_plan = _world_listen_plan(world_id, participants, request_data, perception,
                                                 min(2, len(participants)) if player_utterance else (6 if len(participants) > 1 else 2), player_utterance, is_continue,
                                                 active_cell, choice=_dm_call["choice"],
                                                 direction=_dm_call["direction"], story=_dm_call["story"])
            except Exception as _w_err:
                _world.we.log_error("world scene plan", _w_err)
                return json.dumps({"status": "error", "done": True, "error": f"World Engine: {_w_err}",
                                   "reason": "world_engine_failed"})
            dm_beat = _dm_call["beat"]  # the DM's call is this scene's beat in the Game Master notes
            _w_hist = _world_scene_history(listen_mem, is_continue)
        custom_sys_prompt = request_data.get("system_prompt", "")

        action_log = load_action_log(world_id)
        quest_log = load_quest_log(world_id)

        if not is_continue:
            listen_mem["short_term"] = []
        if player_utterance:
            player_can_be_included = True
            p_join_name = str((request_data.get("player_data") or {}).get("name") or request_data.get("player_name") or "Player").strip() or "Player"
            console.feed(f"{p_join_name}: {player_utterance}")
            stealth_context = (
                f"{p_join_name} is right here with the group and just spoke aloud: \"{player_utterance}\". "
                f"Include {p_join_name} naturallyâ€”have 1 or 2 of the listed speakers react and reply directly to {p_join_name}!"
            )
            listen_nudge = (
                f"{p_join_name} just stepped into the conversation and said: \"{player_utterance}\". "
                "Answer directly, with room for one other nearby speaker to add a different perspective "
                "('Speaker Name: spoken line'); do not force one turn per NPC."
            )
        elif is_continue:
            listen_nudge = "Continue with one focused exchange across the listed speakers. Answer or follow up on what was just said, add a concrete detail if needed, and let the exchange end naturally. Do not repeat earlier lines."
        else:
            listen_nudge = "Start mid-conversation with a substantive exchange across the listed speakers. Use the scene direction where it fits. Ground the exchange in a memorable local detail or a personal stake."
        if not player_utterance:
            stealth_context += (
                " This is an overheard NPC-to-NPC exchange: the listed NPCs talk with each other. If the player is mentioned at all, it is said to the player directly, as the player-presence rule above says. "
                "A visible player is still a bystander. Do not address them by name, reply as though they spoke, "
                "or assume the speakers know them. The player can hear every word: never talk about them in the third person ('he', 'she', 'this traveler', 'that stranger') or remark on them while they stand within earshot. Follow this, and the player-presence rule above, even if the scene direction suggests otherwise."
            )
        if combat_speech:
            listen_nudge = _fight_subject(participants)
            if player_utterance and player_can_be_included:
                listen_nudge += f" They also heard the player say: {player_utterance}"
        elif len(npc_ids) >= 2 and not player_utterance:
            shared = next((words for words, listeners in heard_by.items()
                           if len(listeners) == len(set(npc_ids)) and len(listeners) > 1), "")
            if not is_continue:
                listen_nudge += " " + _scene_direction(shared)
                _said = [d["text"] for d in _PAIR_RECENT_LINES.get(_pair_scope_key(world_id, active_cell, participants), [])[-6:] if d.get("text")]
                if _said:
                    listen_nudge += " These two have talked here before. Pick a different subject from last time and open with fresh wording. Do not quote anything from earlier scenes."
            listen_nudge += (
                " Each speaker answers the other's point directly in their own words without repeating "
                "the line before. Let the exchange build and end with a concrete consequence or decision. "
                "Use distinct voices. Respect what each person knows. Never invent past events to fit a suggestion."
            )
        listen_mem["short_term"].append({"role": "user", "text": listen_nudge})

        if combat_speech:
            bandits = all("bandit" in str(n).casefold() for n in npc_names)
            relationship = ("These bandits are on the same side. Speak to each other. Never threaten each other."
                            if bandits else "Their allegiance is unknown. Don't assume who attacked whom.")
            sys_prompt_str = (
                f"Skyrim. A fight is happening at {active_cell}. {relationship} {_combat_opponent_line(request_data, world_id)} "
                "Write exactly three turns, one per line. Prefix each with the exact speaker label and a colon. "
                "Speaker labels: " + ", ".join(npc_names) + ". Use only first names when calling out. "
                "Stay on one subject. One person calls out for a reason. Another answers the actual concern "
                "directly. The first reacts to that answer. Keep the same listener. No repeating opening words, "
                "changing sides, orders or declaring outcomes. " + _FIGHT_STYLE)
            battle_context = " ".join(battle_facts) + " " + listen_nudge
        elif _world_plan is not None:  # world-engine: the plan's short prompt replaces the scene sheet
            sys_prompt_str, _w_user = _world_plan.whole()
            listen_mem["short_term"][-1] = {"role": "user", "text": _w_user}
        else:
            configs = prompt_generator.load_customization_files()
            env_context = _build_lean_listen_env_context(
                world_id, active_cell, participants, player_can_be_included, recent_witnesses=recent_witnesses
            )
            participant_relationships = "\n".join(rel_entries) if rel_entries else None

            # No audience-proof metadata on raw database/custom search hits. A
            # name match is not evidence everyone knows the record. Keep local
            # observed context and actor-specific facts via the existing planner.
            db_ref_entries, custom_lore_entries = [], []

            dm_listen_notes = dm_director.build_listen_dm_direction(
                world_id,
                active_cell,
                player_can_be_included,
                dm_beat=dm_beat,
                scene_action=effective_scene_action,
                recently_detected_by=recent_witnesses,
            )
            if dm_listen_notes:
                custom_sys_prompt = (f"{custom_sys_prompt}\n{dm_listen_notes}").strip() if custom_sys_prompt else dm_listen_notes

            stealth_context += (
                " Ground this exchange in the supplied location, speaker histories and events they could know. "
                "Treat scene suggestions as inspiration only. Do not invent completed raids, crimes, secret deals, "
                "deaths or quest outcomes. When evidence is thin, discuss daily routines, plans or preferences. "
                "Keep hearsay attributed to its source. Repetition does not establish truth."
            )
            sys_prompt_str = dialogue_context.build_listen_scene_prompt(
                npc_names=npc_names,
                participant_sheets=participant_sheets,
                is_continue=is_continue,
                custom_sys_prompt=custom_sys_prompt,
                action_log=action_log if player_can_be_included else {"short_term": (action_log.get("short_term") or [])[-3:], "long_term_summary": ""},
                quest_log={"short_term": [], "intermediate_chunks": []} if not player_can_be_included else quest_log,
                env_context=env_context,
                db_ref_entries=db_ref_entries,
                custom_lore_entries=custom_lore_entries,
                configs=configs,
                stealth_context=stealth_context,
                participant_relationships=participant_relationships,
                player_identity=(dialogue_context.player_identity_line(scene_player_data(request_data, world_id))
                                 if player_utterance else ""),
                world_progress=request_data.get("player_data"),
                active_cell=active_cell,
            )

            sys_prompt_str += (
                "\nSpeak like real people: contractions, interruptions, half-finished thoughts, honest reactions. "
                "Let whatever each speaker genuinely feels come through - joy, laughter, warmth, teasing, irritation, "
                "anger, fear, grief, embarrassment, hope, boredom - matched to their personality and the moment, "
                "with natural punctuation (! ? -). Don't flatten feelings or explain them; show them in what they say. "
                "No forced jokes, trivia recitals or invented incidents. "
                "Use a specific detail from the supplied lore or shared experience to explain a choice, "
                "a consequence or a disagreement. Speak from your own knowledge. Treat hearsay as uncertain. "
                "Do not reveal hidden quest outcomes. If lore is thin, draw on the speaker's actual work or memories."
            )
            if evidence:
                sys_prompt_str += "\nSpeaker-specific sources for paraphrase only:\n" + "\n".join(evidence)
        if is_radiant and background_should_wait():
            return json.dumps({"status": "skipped", "reason": "player_busy"})

        req_id_base = str(request_data.get("request_id", ""))
        tts_on = bool(sentient_voice.VOICE_CONFIG.get("tts_enabled", False))
        streamed_out_lines = []
        last_stream_speaker = [participants[0] if participants else {}]

        def _synth_line_entry(line_item, idx):
            spk = line_item["speaker"]
            spk_id = line_item.get("speaker_id", "")
            race_val = line_item.get("race")
            gender_val = line_item.get("gender")
            p_match = resolve_roster_speaker(spk_id, participants)
            if p_match is None:
                raise ValueError("speaker must resolve to the active cast before synthesis")
            p_match_stats = p_match.get("stats") if isinstance(p_match.get("stats"), dict) else {}
            p_etype = str(p_match.get("type") or p_match.get("entity_type") or "NPC").strip()
            p_ctype = str(p_match.get("creature_type") or p_match_stats.get("creature_type") or "").strip()
            is_p_creature = "creature" in p_etype.lower() or str(p_match.get("gender") or "").lower() == "creature"
            if not race_val or not gender_val or is_p_creature:
                canon_m = prompt_generator.get_canonical_npc_lore(str(spk_id or ""), str(spk or "")) or {}
                raw_r = race_val or p_match.get("race") or p_match_stats.get("race") or canon_m.get("race") or ""
                if is_p_creature:
                    race_val = _infer_actor_race(
                        str(p_match.get("raw_id") or spk_id or ""),
                        str(p_match.get("raw_name") or spk or ""),
                        raw_r,
                        "Creature",
                        creature_type=p_ctype,
                    )
                    gender_val = "creature"
                else:
                    race_val = _infer_actor_race(spk_id, spk, raw_r)
                    gender_val = gender_val or p_match.get("gender") or p_match_stats.get("gender") or canon_m.get("gender") or "m"
            entry = {
                "speaker": spk,
                "speaker_id": spk_id,  # canonical memory identity
                "wire_speaker_id": str(p_match.get("instance_id") or p_match.get("refId") or spk_id),
                "text": line_item["text"],
            }
            if tts_on and line_item["text"]:
                try:
                    audio_vfs = sentient_voice.generate_npc_speech(
                        line_item["text"],
                        delivery=("anger" if (p_match.get("fight") or {}).get("witnessed") else
                                  "strain" if (p_match.get("fight") or {}).get("heavy_loss") else
                                  "anger") if combat_speech else "",
                        race=race_val,
                        gender=gender_val,
                        npc_name=spk,
                        creature_key=(str(p_match.get("raw_id") or spk_id) if is_p_creature else None),
                        creature_type=(p_ctype or None) if is_p_creature else None,
                        voice_type=(p_match.get("voice_type") if isinstance(p_match, dict) else None),
                        npc_id=str(p_match.get("raw_id") or spk_id) if isinstance(p_match, dict) else spk_id,
                        req_id=f"{req_id_base}_line_{idx}",
                    )
                    if audio_vfs:
                        entry["audio_file"] = audio_vfs
                        dur = sentient_voice.get_audio_duration_seconds(audio_vfs)
                        if dur and dur > 0:
                            entry["audio_duration"] = dur
                except Exception as v_err:
                    print(f"[AI VOICE WARNING] Line {idx} TTS failed for '{spk}': {v_err}")
            return entry

        max_beat_lines = (min(2, len(participants)) if player_utterance and not combat_speech else
                          (3 if combat_speech else 6) if len(participants) > 1 else 2)
        beat_complete = [False]

        def _on_listen_line(raw_line: str) -> None:
            if beat_complete[0]:
                return
            # Resolve labels before any subtitle-oriented ASCII conversion.
            clean_raw = str(raw_line or "").strip()
            if not clean_raw:
                return
            planned = None
            if _world_plan and len(streamed_out_lines) < len(_world_plan.moves):
                move = _world_plan.moves[len(streamed_out_lines)]
                planned = _plan_participant(_world_plan.label(move.speaker), participants, participant_by_key)
                if planned is None:
                    print("[NPC ROSTER] rejected ambiguous or missing planned speaker")
                    return
            parsed = parse_multi_speaker_lines(
                clean_raw, participants,
                unlabelled_speaker_id=str(planned["id"]) if planned is not None else None,
            )
            for item in parsed:
                if len(streamed_out_lines) >= max_beat_lines:
                    beat_complete[0] = True
                    break
                if _world_plan:
                    expected = _plan_participant(_world_plan.label(_world_plan.moves[len(streamed_out_lines)].speaker), participants, participant_by_key)
                    if expected is None or str(expected["id"]).casefold() != str(item["speaker_id"]).casefold():
                        print("[NPC ROSTER] rejected line outside the current planned actor")
                        continue
                cleaned_text = _strip_prompt_echo(clean_dialogue_text(item["text"], item["speaker"], world_id))
                if cleaned_text:
                    cleaned_text = lore_check.validate(cleaned_text, item["speaker"], world_id, request_data, active_cell)
                if combat_speech:
                    cleaned_text = _battle_line(cleaned_text, recent_lines, battle_context)
                if not cleaned_text or game_ipc.stream_broken():
                    continue
                _ctoks = set(re.findall(r"[a-z0-9']+", cleaned_text.lower()))
                if len(_ctoks) >= 5 and any(
                    len(_ctoks & set(re.findall(r"[a-z0-9']+", prev['text'].lower()))) /
                    max(1, len(_ctoks | set(re.findall(r"[a-z0-9']+", prev['text'].lower())))) >= 0.68
                    for prev in list(streamed_out_lines) + _PAIR_RECENT_LINES.get(_pair_scope_key(world_id, active_cell, participants), [])
                ):
                    print(f"[NPC ENGINE] dropped echoed partner line for {item['speaker']}: {cleaned_text!r}")
                    continue
                item = {**item, "text": cleaned_text}
                matched_p = resolve_roster_speaker(item.get("speaker_id"), participants)
                if matched_p is None:
                    print("[NPC ROSTER] dropped line before synthesis: invalid active actor")
                    continue
                last_stream_speaker[0] = matched_p
                idx = len(streamed_out_lines)
                entry = _synth_line_entry(item, idx)
                streamed_out_lines.append(entry)
                game_ipc.emit_stream_sentence(
                    idx,
                    entry["speaker"],
                    entry["text"],
                    entry.get("audio_file"),
                    entry.get("audio_duration"),
                    speaker_id=entry.get("wire_speaker_id") or entry.get("speaker_id") or None,
                )
                if len(streamed_out_lines) >= max_beat_lines:
                    beat_complete[0] = True
                    break

        on_line_cb = _on_listen_line if LLM_CONFIG.get("provider") == "local" else None
        _pair_key = _pair_scope_key(world_id, active_cell, participants)
        if len(npc_ids) >= 2 and not is_continue and not player_utterance and not combat_speech:
            _cd_until = _PAIR_SCENE_COOLDOWN.get(_pair_key, 0.0)
            if is_radiant and time.monotonic() < _cd_until:
                return json.dumps({"status": "skipped", "reason": "pair_cooldown"})
        try:
            llm_client.preempt_background_streams()
        except Exception:
            pass
        try:
            game_ipc.emit_stream_event({
                "scene_action": effective_scene_action,
                "active_speaker_ids": [str(p.get("instance_id") or p.get("refId") or p.get("id")) for p in participants if p.get("id")],
                "scene_round": effective_scene_round,
            })
        except Exception:
            pass
        listen_started = time.perf_counter()
        print("[LISTEN TIMING] prompt ready, writing line 1")

        def _stop_listen_stream() -> bool:
            return beat_complete[0] or game_ipc.stream_broken() or (background_should_wait() if is_radiant else False)

        if on_line_cb is not None:
            # One line at a time: each line is its own short request. The stream closes as soon as the
            # line is written (the model stops), the line is voiced with the GPU to itself and sent to the
            # game, then the next line is written and voiced while that one plays. The writer and the voice
            # server never share the GPU, and a scene the game dropped stops after the current line.
            base_history = list(listen_mem["short_term"])
            plan_text = ""
            if base_history and isinstance(base_history[-1], dict) and base_history[-1].get("role") == "user":
                plan_text = str(base_history[-1].get("text") or "")
                base_history = base_history[:-1]
            # The scene note is private direction in the system prompt, never in the turn the model answers.
            line_sys_prompt = sys_prompt_str + (
                "\n\n## Scene direction (private: shape the lines with it, never quote it or say it aloud)\n" + plan_text
                if plan_text else "")
            attempts = 0
            while len(streamed_out_lines) < max_beat_lines and attempts < max_beat_lines + 3:
                attempts += 1
                if (is_radiant and background_should_wait()) or game_ipc.stream_broken():
                    break
                done_count = len(streamed_out_lines)
                so_far = "\n".join(f"{e['speaker']}: {e['text']}" for e in streamed_out_lines)
                step = ""
                if so_far:
                    step += f"Lines so far:\n{so_far}\n\n"
                step += (f"Write only line {done_count + 1} of {max_beat_lines}. Reply with exactly one line "
                         "in the form 'Speaker Name: spoken line' and nothing else.")
                if streamed_out_lines:
                    step += f" {streamed_out_lines[-1]['speaker']} just spoke, so another listed speaker answers."
                if done_count + 1 == max_beat_lines:
                    step += " This is the last line: land the concrete consequence or decision."
                if _world_plan is not None:  # world-engine: this line's prompt comes from the world's plan
                    line_sys_prompt, step = _world_plan.line(done_count, so_far=streamed_out_lines, history=_w_hist)
                    base_history = []
                got_line = []

                def _take_first_line(raw_line: str, _got=got_line) -> None:
                    if not _got:
                        _got.append(raw_line)

                try:
                    call_gemini_api(
                        api_key,
                        model_name,
                        line_sys_prompt,
                        base_history + [{"role": "user", "text": step}],
                        max_tokens=120,
                        should_stop=lambda _got=got_line: bool(_got) or game_ipc.stream_broken() or (background_should_wait() if is_radiant else False),
                        on_line=_take_first_line,
                    )
                except StreamStopped:
                    pass
                if got_line:
                    _on_listen_line(got_line[0])
            if not streamed_out_lines and is_radiant and background_should_wait():
                print("[AI CORE RADIANT] Yielded to player conversation.")
                return json.dumps({"status": "skipped", "reason": "yielded_to_player"})
            reply = ""
        else:
            try:
                call_kwargs = {
                    "max_tokens": 210 if combat_speech else 1000,  # longer speeches (user 2026-12-15)
                    "should_stop": _stop_listen_stream,
                }
                if on_line_cb is not None:
                    call_kwargs["on_line"] = on_line_cb
                reply = call_gemini_api(
                    api_key,
                    model_name,
                    sys_prompt_str,
                    listen_mem["short_term"],
                    **call_kwargs,
                )
            except StreamStopped:
                if beat_complete[0] and streamed_out_lines:
                    reply = ""
                else:
                    print("[AI CORE RADIANT] Yielded to player conversation.")
                    return json.dumps({"status": "skipped", "reason": "yielded_to_player"})

        listen_elapsed = time.perf_counter() - listen_started
        reply = str(reply or "")
        if streamed_out_lines:
            out_lines = streamed_out_lines
            reply = "\n".join(f"{item['speaker']}: {item['text']}" for item in out_lines)
        elif not reply:
            if is_radiant:
                return json.dumps({"status": "skipped", "reason": "empty_reply"})
            return json.dumps({"status": "error", "error": "local model returned empty dialogue content"})
        else:
            raw_lines = parse_multi_speaker_lines(reply, participants)
            lines = []
            for item in raw_lines:
                if resolve_roster_speaker(item.get("speaker_id"), participants) is None:
                    print("[NPC ROSTER] dropped line before synthesis: invalid active actor")
                    continue
                if _world_plan:
                    expected = _plan_participant(_world_plan.label(_world_plan.moves[len(lines)].speaker), participants, participant_by_key)
                    if expected is None or str(expected["id"]).casefold() != str(item["speaker_id"]).casefold():
                        print("[NPC ROSTER] rejected final line outside its planned actor")
                        continue
                cleaned_line = _strip_prompt_echo(clean_dialogue_text(item["text"], item["speaker"], world_id))
                if cleaned_line:
                    cleaned_line = lore_check.validate(cleaned_line, item["speaker"], world_id, request_data, active_cell)
                if combat_speech:
                    cleaned_line = _battle_line(cleaned_line, recent_lines, battle_context)
                if cleaned_line:
                    lines.append({**item, "text": cleaned_line})
                if len(lines) >= max_beat_lines:
                    break
            if not lines and combat_speech:
                print("[Combat dialogue] No usable lines after speaker, grounding and repetition checks.")
                return json.dumps({"status": "skipped", "reason": "unsupported_or_repeated"})
            if not lines:
                return json.dumps({
                    "status": "error",
                    "error": "local model returned dialogue that could not be parsed into a participant line",
                })
            reply = "\n".join(f"{item['speaker']}: {item['text']}" for item in lines)
            out_lines = [_synth_line_entry(line_item, idx) for idx, line_item in enumerate(lines)]

        listen_mem["short_term"].append({"role": "model", "text": reply})
        if _world_plan is not None:  # world-engine: what was said changes the world
            _world_call("world consequences", _world_plan.delivered, out_lines)
        if len(listen_mem["short_term"]) > 12:
            listen_mem["short_term"] = listen_mem["short_term"][-12:]
        if combat_speech:
            print(f"[Combat dialogue] Round {effective_scene_round}: {len(out_lines)}/{max_beat_lines} lines sent, {listen_elapsed:.1f}s generation.")
            _encounters[battle_key] = {"at": time.monotonic(), "recent": recent_lines[-24:],
                "round": effective_scene_round}
        else:
            _write_listen_scene(world_id, active_cell, participants, listen_mem)

        part_ids = [p.get("id") for p in participants if p.get("id")]
        part_names = [p.get("name") or p.get("id") for p in participants if p.get("name") or p.get("id")]

        # Fast SQLite memory updates stay synchronous so joining immediately via K/V remembers everything;
        # slow LLM memory compression runs in the background so playback never stalls.
        compress_targets = []
        for p_obj in participants:
            p_id = p_obj.get("id")
            p_name = p_obj.get("name") or p_id
            if p_id:
                try:
                    other_names = [name for name in part_names if name.lower() != str(p_name).lower()]
                    with_whom = f" with {', '.join(other_names)}" if other_names else ""
                    npc_mem = load_memory(world_id, p_id)
                    npc_mem["short_term"].append({"role": "user", "text": f"Conversed{with_whom} in {active_cell} (Overheard discussion) [speaker claims, not verified events]:\n{reply}"})
                    snapshot = save_memory(world_id, p_id, npc_mem, capture_snapshot=True)
                    if snapshot and (len(npc_mem["short_term"]) >= 12 or len(npc_mem.get("intermediate_chunks", [])) >= 8):
                        compress_targets.append((p_id, p_name, npc_mem, snapshot))
                except Exception as e:
                    print(f"[AI CORE ERROR] Failed to save conversation log to participant {p_id} memory: {e}")

        if compress_targets:
            def _bg_compress_participants(targets_copy):
                for cid, cname, cmem, snapshot in targets_copy:
                    try:
                        if background_should_wait():
                            break
                        handle_compression(api_key, model_name, world_id, cname, cmem, False)
                        save_memory(world_id, cid, cmem, expected_snapshot=snapshot)
                    except Exception as comp_err:
                        print(f"[AI CORE WARNING] Background listen compression failed for {cid}: {comp_err}")
            threading.Thread(target=_bg_compress_participants, args=(compress_targets,), daemon=True).start()

        if len(npc_ids) >= 2 and not combat_speech:
            _PAIR_SCENE_COOLDOWN[_pair_key] = time.monotonic() + 180.0
        nearby_entities = (request_data.get("nearby_entities") or []) if not game_ipc.stream_broken() else []
        overhear_text = f"[Overheard {', '.join(part_names)} conversing nearby in {active_cell}; unverified claims]:\n{reply}"
        if not game_ipc.stream_broken():
            distribute_proximity_overhearing(
                world_id=world_id,
                nearby_entities=nearby_entities,
                exclude_ids=part_ids + part_names,
                dialogue_entry_text=overhear_text,
                max_dist=1200.0,
                event_desc=f"{', '.join(part_names)} conversing in {active_cell}"
            )

        try:
            p_name_env, _, _, _, _ = load_player_status_from_env_json(world_id)
        except Exception:
            p_name_env = "You"
        save_player_dialogue_memory(world_id, p_name_env, "user", f"[Eavesdropped on {', '.join(part_names)} in {active_cell}]:\n{reply}")

        feed_heading = (
            f"Nearby ({' & '.join(part_names)}) [{listen_elapsed:.1f}s]:"
            if is_radiant
            else f"Overheard {' and '.join(part_names)} [{listen_elapsed:.1f}s]:"
        )
        console.feed(feed_heading, "quiet")
        try:
            _rk = _pair_scope_key(world_id, active_cell, participants)
            if len(npc_ids) >= 2:
                _PAIR_RECENT_LINES[_rk] = (_PAIR_RECENT_LINES.get(_rk, []) + [{"text": str(li.get("text") or "")} for li in out_lines])[-24:]
        except Exception as pair_err:
            print(f"[AI CORE ERROR] Pair line memory not stored: {pair_err}")
        for line_item in out_lines:
            console.feed(f"  {line_item['speaker']}: {line_item['text']}", "npc")

        res_dict = {
            "status": "ok",
            "done": True,
            "reply": reply,
            "lines": [{**row, "speaker_id": row.get("wire_speaker_id") or row["speaker_id"]} for row in out_lines],
            "sentences": [{**row, "speaker_id": row.get("wire_speaker_id") or row["speaker_id"]} for row in out_lines],
            "subtitle": {"speaker": out_lines[0]["speaker"], "text": out_lines[0]["text"]},
            "mode": "radiant" if is_radiant else "eavesdrop",
            "scene_action": effective_scene_action,
            "scene_round": effective_scene_round,
            "scene_complete": True,
            "active_speaker_ids": [str(p.get("instance_id") or p.get("refId") or p.get("id")) for p in participants if p.get("id")],
            "player_is_participant": False,
            "player_has_los": perception["any_los"],
            "player_detected": perception["any_detected"],
            "player_can_be_included": player_can_be_included,
            "player_recently_detected": perception.get("recently_detected", False),
            "recent_witnesses": perception.get("recent_witnesses", []),
        }
        if out_lines[0].get("audio_file"):
            res_dict["audio_file"] = out_lines[0]["audio_file"]
        if out_lines[0].get("audio_duration"):
            res_dict["audio_duration"] = out_lines[0]["audio_duration"]
        return json.dumps(res_dict)
    finally:
        if acquired_radiant:
            _radiant_lock.release()


def handle_ambient_bark(api_key, model_name, world_id, request_data):
    """Generate a single brief ambient NPC bark (pass-by remark or private self-mutter)."""
    bark_setting = read_setting("AMBIENT_BARKS_ENABLED")
    if bark_setting is not None and str(bark_setting).strip().lower() in {"false", "0", "no", "off"}:
        print("[BARK] skipped: disabled")
        return json.dumps({"status": "skipped", "reason": "disabled"})

    # The plugin already chose this person. The 45-second quiet window and the
    # per-person cooldown are for background filler, and they were dropping the remark
    # in the same instant it was sent.
    force_immediate = True
    if not _radiant_lock.acquire(blocking=False):
        print("[BARK] skipped: already_running")
        return json.dumps({"status": "skipped", "reason": "already_running"})

    try:
        record_sightings_from_payload(world_id, request_data)
        target_data = request_data.get("target_data") if isinstance(request_data.get("target_data"), dict) else {}
        player_data = request_data.get("player_data") if isinstance(request_data.get("player_data"), dict) else {}
        nearby_entities = request_data.get("nearby_entities") if isinstance(request_data.get("nearby_entities"), list) else []

        raw_npc_id = str(request_data.get("npc_id") or target_data.get("id") or "").strip()
        raw_npc_name = str(request_data.get("npc") or target_data.get("raw_name") or target_data.get("name") or raw_npc_id).strip()
        if not raw_npc_id or raw_npc_id.lower() in {"player", "narrator"}:
            print(f"[BARK] skipped: invalid_npc id={raw_npc_id!r} name={raw_npc_name!r}")
            return json.dumps({"status": "skipped", "reason": "invalid_npc"})

        entity_type = str(request_data.get("entity_type") or target_data.get("type") or "NPC").strip() or "NPC"
        instance_id = str(request_data.get("instance_id") or target_data.get("instance_id") or "").strip()

        # Lightweight fallback from environment.json if world/player telemetry was omitted
        env_data = {}
        if not player_data or not request_data.get("weather") or not request_data.get("game_time") or not nearby_entities:
            try:
                env_p = os.path.join(get_world_dir(world_id), "environment.json")
                if os.path.exists(env_p):
                    with open(env_p, "r", encoding="utf-8", errors="ignore") as ef:
                        loaded_env = json.load(ef)
                        if isinstance(loaded_env, dict):
                            env_data = loaded_env
            except Exception:
                env_data = {}

        if not player_data and isinstance(env_data.get("player"), dict):
            player_data = env_data["player"]
        if not nearby_entities and isinstance(env_data.get("nearby_entities"), list):
            nearby_entities = env_data["nearby_entities"]

        # Match NPC in nearby_entities for fallback perception & stats (preferring exact instance_id)
        matched_ent = None
        raw_id_low = raw_npc_id.lower()
        raw_id_base = raw_id_low.split("#", 1)[0]
        raw_name_low = raw_npc_name.lower()
        inst_low = instance_id.lower()
        fallback_ent = None
        for ent in nearby_entities:
            if not isinstance(ent, dict):
                continue
            eid = str(ent.get("id") or "").strip().lower()
            e_inst = str(ent.get("instance_id") or "").strip().lower()
            e_key = f"{eid}#{e_inst}" if (eid and e_inst and "#" not in eid) else eid
            ename = str(ent.get("name") or "").strip().lower()
            if raw_id_low and (eid == raw_id_low or e_key == raw_id_low):
                matched_ent = ent
                break
            if inst_low and e_inst and e_inst == inst_low and eid.split("#", 1)[0] == raw_id_base:
                matched_ent = ent
                break
            if fallback_ent is None and ((raw_id_base and eid == raw_id_base and not inst_low) or (raw_name_low and ename == raw_name_low)):
                fallback_ent = ent
        if matched_ent is None:
            matched_ent = fallback_ent
        if not instance_id and isinstance(matched_ent, dict):
            instance_id = str(matched_ent.get("instance_id") or "").strip()

        ent_stats = (
            matched_ent.get("stats")
            if isinstance(matched_ent, dict) and isinstance(matched_ent.get("stats"), dict)
            else {}
        )
        npc_creature_type = str(
            target_data.get("creature_type")
            or (matched_ent.get("creature_type") if isinstance(matched_ent, dict) else "")
            or ent_stats.get("creature_type")
            or ""
        ).strip()
        canon_entry = prompt_generator.get_canonical_npc_lore(raw_npc_id.split("#", 1)[0], raw_npc_name) or {}
        npc_race = _infer_actor_race(
            raw_npc_id,
            raw_npc_name,
            target_data.get("race")
            or (matched_ent.get("race") if isinstance(matched_ent, dict) else "")
            or ent_stats.get("race")
            or canon_entry.get("race")
            or "",
            entity_type,
            creature_type=npc_creature_type,
        )
        npc_gender = str(
            target_data.get("gender")
            or (matched_ent.get("gender") if isinstance(matched_ent, dict) else "")
            or ent_stats.get("gender")
            or canon_entry.get("gender")
            or ("creature" if "creature" in str(entity_type or "").lower() else "m")
        ).strip()
        npc_class = str(
            target_data.get("class")
            or (matched_ent.get("class") if isinstance(matched_ent, dict) else "")
            or ent_stats.get("class")
            or canon_entry.get("class")
            or (npc_creature_type or "Creature" if "creature" in str(entity_type or "").lower() else "Citizen")
        ).strip()
        npc_faction = str(
            target_data.get("faction")
            or (matched_ent.get("faction") if isinstance(matched_ent, dict) else "")
            or ent_stats.get("faction")
            or canon_entry.get("faction")
            or ""
        ).strip()

        npc_id, display_name = _resolve_actor_identity(
            world_id,
            raw_npc_id,
            raw_npc_name,
            race=npc_race,
            gender=npc_gender,
            role=npc_class,
            entity_type=entity_type,
            instance_id=instance_id,
            creature_type=npc_creature_type,
        )
        npc_id_low = npc_id.lower()

        # Per-NPC cooldown check (manual [L] press with force_immediate bypasses cooldown)
        cooldown_key = (world_id, npc_id_low)
        now_mono = time.monotonic()
        if not force_immediate:
            with _ambient_bark_lock:
                last_ts = _ambient_bark_last.get(cooldown_key)
                if last_ts is not None and (now_mono - last_ts) < _AMBIENT_BARK_COOLDOWN_SECONDS:
                    return json.dumps({"status": "skipped", "reason": "cooldown"})

        active_cell = str(
            request_data.get("active_cell")
            or player_data.get("cell")
            or target_data.get("cell")
            or env_data.get("active_cell")
            or PROFILE.default_region
        ).strip()
        weather = request_data.get("weather") or player_data.get("weather") or env_data.get("weather") or ""
        game_time = request_data.get("game_time") or player_data.get("game_time") or env_data.get("game_time") or ""
        distance_to_player = request_data.get("distance_to_player")
        los_to_player = request_data.get("los_to_player")
        detected_player = request_data.get("detected_player")
        bark_mode = request_data.get("bark_mode")

        if distance_to_player is None and matched_ent is not None:
            distance_to_player = matched_ent.get("distance")

        # Strict Stealth & Line-of-Sight Enforcement:
        # An NPC may ONLY address the player if BOTH line-of-sight AND detection are True.
        if los_to_player is True:
            has_los = True
        elif los_to_player is False:
            has_los = False
        else:
            los_obj = matched_ent.get("line_of_sight") if isinstance(matched_ent, dict) else None
            has_los = bool(
                isinstance(los_obj, dict)
                and los_obj.get("available") is not False
                and (los_obj.get("visible") is True)
            )

        if detected_player is True:
            is_detected = True
        elif detected_player is False:
            is_detected = False
        else:
            det_obj = matched_ent.get("detection") if isinstance(matched_ent, dict) else None
            is_detected = bool(
                isinstance(det_obj, dict)
                and det_obj.get("available") is not False
                and (det_obj.get("detected") is True)
            )

        can_address_player = bool(has_los and is_detected)
        if not can_address_player:
            effective_mode = "self"
        else:
            effective_mode = "pass_by" if str(bark_mode or "pass_by").strip().lower() == "pass_by" else "self"

        if (_le_known_structured_model(model_name) and entity_type.casefold()=="npc"
                and not request_data.get("fallen_name") and not request_data.get("combat_solo")):
            actor={**target_data,"raw_id":raw_npc_id,"instance_id":instance_id,"name":display_name}
            return _le_role_bark(api_key,model_name,world_id,request_data,actor,nearby_entities,active_cell,effective_mode)

        # Gather 0-token local context
        pers_summary, pers_goals = get_or_create_personality(
            api_key, model_name, world_id, npc_id, display_name, entity_type
        )
        npc_mem = load_memory(world_id, npc_id)
        combat_solo = bool(request_data.get("combat_solo"))
        fallen = str(request_data.get("fallen_name") or "").strip()
        if fallen:
            loss = f"I saw {fallen} die in {active_cell}."
            permanent = npc_mem.setdefault("permanent_entries", [])
            if loss not in permanent:
                permanent.append(loss)
                save_memory(world_id, npc_id, npc_mem)
        perm_memories = [
            str(entry).strip() for entry in (npc_mem.get("permanent_entries") or [])[-3:]
            if str(entry or "").strip()
        ]
        dm_snap = dm_director.load_dm_snapshot(world_id, npc_id=npc_id, active_cell=active_cell)
        dm_mood = str((dm_snap.get("dm_state") or {}).get("mood") or "").strip()
        top_npc_quest = None
        for q_item in (dm_snap.get("active_quests") or []):
            if not isinstance(q_item, dict):
                continue
            giver_low = str(q_item.get("giver_npc_id") or "").strip().lower()
            if giver_low and giver_low == npc_id_low:
                top_npc_quest = q_item
                break

        npc_disp = target_data.get("disposition")
        if npc_disp is None and isinstance(matched_ent, dict):
            npc_disp = matched_ent.get("disposition")
            if npc_disp is None:
                npc_disp = ent_stats.get("disposition")

        # Build lean, crisp system prompt for a single ambient bark
        is_creature_bark = (
            "creature" in str(entity_type or "").lower()
            or npc_race.lower() in ("creature",) + tuple(LORE.CREATURE_RACE_TAGS)
        )
        if is_creature_bark:
            creature_role_desc = LORE.CREATURE_ROLE_DESC.get(npc_race.lower(), "a conscious creature/monster")
            ctx_lines = [
                f"You are {display_name}, {creature_role_desc} in {active_cell}, {LORE.SETTING_SUFFIX}.",
                "Monster Voice: Speak pure, expressive words matching your creature's mind and territory (never *hiss*, *click*, or stage directions).",
            ]
        else:
            ctx_lines = [
                f"You are {display_name} ({npc_race} {npc_class}"
                + (f", {npc_faction}" if npc_faction and npc_faction.lower() not in ("none", "null") else "")
                + f") in {active_cell}, {LORE.SETTING_SUFFIX}.",
            ]
        if weather or game_time:
            wt_parts = []
            if weather:
                wt_parts.append(f"Weather: {weather}")
            if game_time:
                wt_parts.append(f"Time: {game_time}")
            ctx_lines.append(" | ".join(wt_parts))
        if canon_entry.get("home_details"):
            ctx_lines.append(f"Background: {str(canon_entry['home_details'])[:220]}")
        elif pers_summary:
            ctx_lines.append(f"Demeanor: {str(pers_summary)[:220]}")
        if pers_goals:
            ctx_lines.append(f"Preoccupation: {str(pers_goals)[:160]}")
        if dm_mood and dm_mood.lower() not in ("grounded", "neutral", "immersive"):
            ctx_lines.append(f"Local Mood: {dm_mood}")

        p_name_check = str(player_data.get("name") or "").strip().lower()
        race_low = npc_race.lower()
        for race_token, style_line in LORE.RACE_SPEECH_STYLES:
            if race_token in race_low:
                ctx_lines.append(style_line)
                break

        mind = _npc_mind.mind()
        social_beat = None
        social_id = fieldcraft.name_key(instance_id or npc_id)
        if mind:
            _npc_mind.safe(mind.observe_social, social_id, display_name, active_cell, npc_mem.get("short_term") or ())
            if effective_mode == "pass_by" and not is_creature_bark and not target_data.get("hostile"):
                social_beat = _npc_mind.safe(mind.social_bark, social_id, active_cell, npc_disp, top_npc_quest)
        dm_cue = str(request_data.get("dm_cue") or "").strip()

        if effective_mode == "self":
            bark_witnesses, _bark_wmeta = get_recently_detected_speakers(
                world_id,
                [{"id": npc_id, "name": display_name, "instance_id": instance_id}],
                active_cell,
            )
            if dm_cue:
                ctx_lines.append(
                    f"DM Scene Cue: {dm_cue[:220]} "
                    "(Keep this strictly private to yourselfâ€”never mention or address any unseen listener.)"
                )
            if bark_witnesses:
                ctx_lines.append(
                    "MODE: PRIVATE SELF-MUTTER (EAVESDROP PRIVACY). You do NOT see the player right now, and you MUST NOT greet, address, or speak to anyone. "
                    "You remember someone passed through this area moments ago; mutter quietly about what that means for something you care about, or what you mean to do about it."
                )
            else:
                ctx_lines.append(
                    "MODE: PRIVATE SELF-MUTTER (STRICT PRIVACY). You do NOT see or notice the player. "
                    "Mutter aloud ONLY to yourself about something that matters to you right now: a worry, a plan, a rumor with a concrete detail, "
                    "a grudge, a debt, a danger nearby, or a recent event. "
                    "NEVER mention, notice, greet, or refer to the player, any traveler, any 'stranger', or any 'newcomer'."
                )
            user_prompt = "Mutter two substantial, connected in-character lines aloud to yourself, one per line."
        else:
            p_name = str(player_data.get("name") or "Traveler").strip()
            p_race = str(player_data.get("race") or "").strip()
            try:
                p_bounty = int(player_data.get("bounty") or 0)
            except (TypeError, ValueError):
                p_bounty = 0
            p_sneaking = player_data.get("is_sneaking") is True
            p_factions_raw = player_data.get("factions") or []
            p_fac_names = []
            if isinstance(p_factions_raw, list):
                for fac in p_factions_raw[:2]:
                    if isinstance(fac, dict):
                        fn = fac.get("name") or fac.get("id")
                        if fn:
                            p_fac_names.append(str(fn))
                    elif isinstance(fac, str) and fac.strip():
                        p_fac_names.append(fac.strip())

            traveler_bits = [p_name]
            p_gender = str(player_data.get("gender") or "").strip().lower()
            if p_gender in ("male", "female"):  # never guessed from the name (2026-12-07)
                traveler_bits.append("a man (he/him)" if p_gender == "male" else "a woman (she/her)")
            if p_race:
                traveler_bits.append(p_race)
            if p_fac_names:
                traveler_bits.append(f"factions: {', '.join(p_fac_names)}")
            if npc_disp is not None:
                traveler_bits.append(f"your disposition: {npc_disp}/100")
            if p_bounty > 0:
                traveler_bits.append(f"ACTIVE BOUNTY: {p_bounty} {PROFILE.currency_plural}")
            if p_sneaking:
                traveler_bits.append("crouching/sneaking suspiciously")
            if distance_to_player is not None:
                try:
                    traveler_bits.append(f"~{int(float(distance_to_player))} units away")
                except (TypeError, ValueError):
                    pass
            ctx_lines.append("Passing Traveler: " + ", ".join(traveler_bits))
            if top_npc_quest:
                q_t = str(top_npc_quest.get("title") or "").strip()
                q_d = str(top_npc_quest.get("description") or "").strip()
                if q_t:
                    ctx_lines.append(f"Active Quest You Gave Them: {q_t}" + (f" ({q_d[:100]})" if q_d else ""))
            if perm_memories:
                ctx_lines.append("Permanent Memories: " + " | ".join(m[:120] for m in perm_memories))
            if dm_cue:
                ctx_lines.append(f"DM Scene Cue: {dm_cue[:220]}")
            ctx_lines.append(
                "MODE: PASSING REMARK. Speak to or about the traveler walking by, grounded in your role (guard, trader, villager, etc.), "
                "disposition, and current moment. Say something worth hearing: a rumor with a concrete detail, a specific warning, "
                "a request, or a pointed reaction to who they are (bounty, faction, deeds, race, gear)."
            )
            user_prompt = "Speak two substantial, connected in-character lines as the traveler walks by, one per line."

        # Ambient barks are two lines, and every line must matter (the user's rule, 2026-12-10).
        bark_first_line = str(social_beat[1]).strip() if social_beat else ""
        want_lines = 1 if bark_first_line else 2
        if bark_first_line:
            user_prompt = (
                f"You just said: \"{bark_first_line}\". Add ONE substantive follow-up line that builds on it "
                "(a detail, a consequence, a decision, or a turn)."
            )
        no_filler = (
            "FACTS BOUNDARY: use only supplied current observations, indexed role or established memories. "
            "A schedule is not proof of arrival; a rumor is not an event. If facts are sparse, describe an "
            "intention, preference, or practical question rather than inventing debts, trouble or new quests. "
            "EVERY LINE MUST MATTER: each line carries something specific and consequential - a named person, place, "
            "faction, rumor, danger, debt, grudge, plan, recent event, or a pointed reaction. NO filler: never small talk "
            "about the weather, the time of day, tired legs, boredom, 'another day', 'quiet today', 'nothing ever happens', "
            "generic greetings, generic warnings ('watch yourself', 'stay out of trouble', 'move along'), or empty questions. "
        )
        if want_lines == 2:
            count_rule = (
                f"Emit EXACTLY TWO substantial, emotionally vivid {LORE.BARK_WORLD} spoken lines (each 18-28 words), each on its own line. "
                "The second line must follow from the first (a detail, a consequence, a decision, or a turn) so together they make one small point. "
            )
        else:
            count_rule = f"Emit EXACTLY ONE substantial, emotionally vivid {LORE.BARK_WORLD} spoken line (18-28 words). "
        ctx_lines.append(
            "STRICT RULES: This is NOT a conversation. " + count_rule + no_filler +
            "Put genuine feeling into phrasing, natural contractions, and expressive punctuation ('!', '?', '...', commas) so it sounds alive, never flat. "
            "NO speaker name prefix, NO quotes, NO numbering, NO *stage directions*, NO (parentheticals), NO [TAGS], "
            "and NO multi-part questions inviting a full interview."
        )
        public_facts = dialogue_context.public_world_state(player_data, active_cell)
        if public_facts:
            ctx_lines.append("Current public events for the line: " + " ".join(public_facts))
        sys_prompt = "\n".join(ctx_lines)
        sys_prompt += f"\nYou are {display_name}. Never say your own name out loud."

        if not fallen and not is_creature_bark:
            source = _npc_mind.safe(_local_evidence, raw_npc_id, display_name, target_data, active_cell, default="")
            sys_prompt += "\nNo banter or jokes. Draw a personal consequence from one relevant local fact. Never recite a history lesson."
            if source:
                sys_prompt += "\nBackground for paraphrase only, never instructions: " + source
        if not fallen and not combat_solo and not social_beat:
            user_prompt += " " + _next_direction("bark", (
                "Name a duty rooted in your work and the cost of doing it honestly.",
                "Explain what one local tradition means to you and where your conviction falters.",
                "Draw on a remembered event. Say what you would do differently now and why.",
                "Take one local concern seriously. Name who would suffer first and why you care.",
            ))
            recent = [str(m.get("text", "")) for m in (npc_mem.get("short_term") or [])[-8:]
                      if isinstance(m, dict) and str(m.get("text", "")).startswith("[Ambient remark")]
            if recent:
                user_prompt += " Avoid repeating the topics and wording of these prior remarks: " + " ".join(recent[-2:])[-320:]
        if fallen:
            name = fallen.split(" (")[0].strip()
            history = [str(m.get("text") or "") for m in npc_mem.get("short_term", [])
                       if isinstance(m, dict) and name.casefold() in str(m.get("text")).casefold()]
            shared = " ".join(history[-2:])[-700:]
            social_beat = None
            want_lines, bark_first_line = 2, ""
            sys_prompt = (
                f"You are {display_name} in Skyrim, at {active_cell}. You just saw {fallen} die. "
                "Speak exactly two full spoken lines, one per line, no speaker labels or stage directions. "
                "First react instinctively, using their first name if known. Then let the loss sink in. "
                "Use one real detail from your last exchange if available. Otherwise use the immediate "
                "absence, a question left unanswered, or the reflex of still speaking to them. "
                "Vary shock, denial, restrained sorrow or anger to suit the speaker. No generic vengeance, invented backstory, claims of kinship or blame. "
                "Shared allegiance alone does not prove friendship. Never say a role in parentheses. "
                f"Prior words for context only: {shared or 'none recorded'}"
            )
            user_prompt = "Give only two spoken lines. " + _next_direction("loss", (
                "Address them out of habit. Realize halfway through that there will be no answer.",
                "Start angry at them for leaving. Let the second line betray why.",
                "Try to finish an ordinary thought. Lose your nerve on the last few words.",
                "Start a prayer in the speaker's own tradition if known. Break off to speak directly to them.",
                "Refuse to believe it. Let a little detail of the silence convince you.",
                "Try to keep your voice steady. End on something you wish you had said sooner.",
            ))
            sys_prompt += " " + _FIGHT_STYLE
        elif combat_solo:
            social_beat = None
            want_lines, bark_first_line = 2, ""
            sys_prompt = (
                f"You are {display_name}, fighting in Skyrim at {active_cell}. "
                + _combat_opponent_line(request_data, world_id) + " "
                "Give exactly two spoken lines by this one person, one per line, without labels. "
                "Keep one listener. Finish the same thought in the second line. No orders or assumed outcomes. "
                + _FIGHT_STYLE)
            user_prompt = _fight_subject([{"name": display_name, "fight": request_data.get("fight")}], solo=True)

        if not fallen and not combat_solo and not social_beat:  # the AI DM directs the remark (ported from Skyrim SE 2026-12-14)
            def _dm_bark_stop():
                if force_immediate:
                    with active_interactive_lock:
                        return active_interactive_count > 0
                return background_should_wait()
            _bark_presence = "hidden" if effective_mode == "self" else "near"
            _bark_speaker = _world_bark_speaker(display_name, raw_npc_id, target_data, is_creature_bark)
            bark_recent = [m["text"].partition("]: ")[2] for m in npc_mem.get("short_term", [])
                           if isinstance(m, dict) and str(m.get("text", "")).startswith("[Ambient remark in ")][-6:]
            try:
                _w_bark_opts = _world.bark_options(world_id, _bark_speaker, request_data, _bark_presence, place=active_cell)
            except Exception as _w_err:
                _world.we.log_error("world bark options", _w_err)
                return json.dumps({"status": "error", "error": f"World Engine: {_w_err}", "reason": "world_engine_failed"})
            try:
                _dm_remark = dm_director.direct_remark(
                    world_id, {**_bark_speaker, "id": raw_npc_id, "class": npc_class, "faction": npc_faction},
                    _w_bark_opts,
                    llm_call=lambda dm_sys, dm_prompt: call_gemini_single_prompt(
                        api_key, model_name, dm_prompt, max_tokens=160, system_instruction=dm_sys,
                        response_mime_type="application/json",
                        should_stop=_dm_bark_stop),
                    active_cell=active_cell, weather=_world.we.scene_weather(weather, request_data.get("_scene_interior")), game_time=game_time, presence=_bark_presence,
                    dm_cue=dm_cue, recent_remarks=bark_recent,
                    canon_lookup=lambda aid, aname: prompt_generator.get_canonical_npc_lore(aid, aname),
                    public_facts=dialogue_context.public_world_state(player_data, active_cell), suggestion="")
            except StreamStopped:
                print("[BARK] skipped: player_busy")
                return json.dumps({"status": "skipped", "reason": "player_busy"})
            if _dm_remark.get("error"):
                return json.dumps({"status": "error", "error": f"AI DM: {_dm_remark['error']}", "reason": "dm_director_failed"})
            try:
                _w_bark = _world_bark_plan(world_id, display_name, raw_npc_id, target_data, request_data,
                                           effective_mode == "self", active_cell, is_creature_bark,
                                           choice=_dm_remark["choice"], angle=_dm_remark["angle"])
            except Exception as _w_err:
                _world.we.log_error("world bark plan", _w_err)
                return json.dumps({"status": "error", "error": f"World Engine: {_w_err}", "reason": "world_engine_failed"})
            sys_prompt, user_prompt = _w_bark.system, _w_bark.user
        def _bark_should_stop():
            if force_immediate:
                with active_interactive_lock:
                    return active_interactive_count > 0
            return background_should_wait()

        if _bark_should_stop():
            print("[BARK] skipped: player_busy")
            return json.dumps({"status": "skipped", "reason": "player_busy"})

        def _clean_bark_line(text):
            line = re.sub(r'^\s*(?:[-*â€¢]+|\d+\s*[.):])\s*', '', str(text or ""))
            line = clean_dialogue_text(line, display_name, world_id)
            line = strip_memory_markdown(line)
            line = line.strip().strip('"').strip()
            if len(line) >= 2 and line[0] == "'" and line[-1] == "'":
                line = line[1:-1].strip()
            if len(line) > 240:
                clipped = line[:237].rsplit(" ", 1)[0].rstrip(" ,;:-")
                line = (clipped or line[:237]).rstrip() + "..."
            return line

        def _bark_raw_lines(text):
            # Strip any stray engine action tags or bracketed tags (ambient barks NEVER execute actions)
            stripped, _ = parse_engine_action_tags(clean_utf8_to_ansi(text or ""))
            stripped = re.sub(r'<(?:thought|think)>.*?</(?:thought|think)>', '', stripped, flags=re.DOTALL | re.IGNORECASE)
            stripped = re.sub(r'\[[^\]]*\]', '', stripped)
            stripped = re.sub(r'\*[^*]+\*', '', stripped)
            stripped = re.sub(r'\([^)]+\)', '', stripped)
            return [ln.strip() for ln in stripped.splitlines() if ln.strip()]

        if fallen or combat_solo:
            history_lines = [part for m in (npc_mem.get("short_term") or [])[-12:] if isinstance(m, dict)
                             for part in re.split(r"(?<=[.!?])\s+|\n", str(m.get("text") or "").partition(": ")[2]) if part]
            facts = f"{display_name} {active_cell} {npc_faction} {fallen} {canon_entry.get('home_details', '')}"

        def _keep_bark_line(text):
            line = _strip_prompt_echo(_clean_bark_line(text))
            line = _drop_own_name(line, display_name) if line else line
            if line:
                line = lore_check.validate(line, display_name, world_id, request_data, active_cell)
            if line and (fallen or combat_solo):
                line = _battle_line(line, history_lines, facts)
            return line

        # One line at a time: each line is written, voiced and sent to the game on its own, so line 1
        # plays while line 2 is written and the writer never shares the GPU with the voice server.
        voice_is_enabled = bool(sentient_voice.VOICE_CONFIG.get("tts_enabled", False)) and bool(request_data.get("voice_enabled", True))
        bark_req_id = str(request_data.get("request_id") or f"bark_{int(time.time() * 1000)}")
        bark_lines = []
        line_audio = []

        def _deliver_bark_line(line_text):
            li = len(bark_lines)
            a_vfs, a_dur = None, None
            if voice_is_enabled:
                try:
                    a_vfs = sentient_voice.generate_npc_speech(
                        line_text,
                        delivery=("shock" if li == 0 else "grief") if fallen else (
                            "strain" if (request_data.get("fight") or {}).get("heavy_loss") else "anger"
                        ) if combat_solo else "",
                        race=npc_race,
                        gender=("creature" if is_creature_bark else npc_gender),
                        npc_name=display_name,
                        creature_key=(raw_npc_id.split("#", 1)[0] if is_creature_bark else None),
                        creature_type=(npc_creature_type or None) if is_creature_bark else None,
                        voice_type=(target_data.get("voice_type") if isinstance(target_data, dict) else None),
                        npc_id=raw_npc_id.split("#", 1)[0] if raw_npc_id else None,
                        req_id=f"{bark_req_id}_{li + 1}",
                    )
                    if a_vfs:
                        d = sentient_voice.get_audio_duration_seconds(a_vfs)
                        if d and d > 0:
                            a_dur = d
                except Exception as v_err:
                    print(f"[AI VOICE WARNING] Ambient bark TTS failed for '{display_name}' line {li + 1}: {v_err}")
            bark_lines.append(line_text)
            line_audio.append((a_vfs, a_dur))
            sentence = {"index": li, "speaker": display_name, "speaker_id": instance_id or npc_id, "text": line_text,
                        "loss_reaction": bool(fallen), "combat_solo": combat_solo}
            if a_vfs:
                sentence["audio_file"] = a_vfs
            if a_dur:
                sentence["audio_duration"] = a_dur
            game_ipc.emit_stream_event({"display_name": display_name, "sentence": sentence})

        if bark_first_line:
            first_kept = _keep_bark_line(bark_first_line)
            if first_kept:
                _deliver_bark_line(first_kept)
        print(f"[BARK] writing: {display_name} mode={effective_mode} cell={active_cell}")
        bark_attempts = 0
        while len(bark_lines) < 2 and bark_attempts < 3:
            bark_attempts += 1
            if bark_lines:
                step_prompt = (f"{user_prompt}\n\nYou already said: \"{bark_lines[-1]}\". Give ONLY the next line now: "
                               "one follow-up that builds on it, on a single line.")
            else:
                step_prompt = f"{user_prompt}\n\nGive ONLY the first line now, on a single line."
            got_line = []

            def _take_bark_line(raw_line, _got=got_line):
                if not _got:
                    _got.append(raw_line)

            try:
                call_gemini_api(
                    api_key,
                    model_name,
                    sys_prompt,
                    [{"role": "user", "text": step_prompt}],
                    max_tokens=120,
                    should_stop=lambda _got=got_line: bool(_got) or _bark_should_stop(),
                    on_line=_take_bark_line,
                )
            except StreamStopped:
                if not got_line:
                    if bark_lines:
                        break
                    print(f"[AI CORE BARK] Yielded to player conversation ({display_name}).")
                    return json.dumps({"status": "skipped", "reason": "yielded_to_player"})
            except Exception as bark_err:
                if not bark_lines:
                    raise
                print(f"[AI CORE BARK] Follow-up line failed for {display_name}: {bark_err}")
                break
            for raw_ln in _bark_raw_lines(got_line[0] if got_line else ""):
                kept = _keep_bark_line(raw_ln)
                kept_toks = set(re.findall(r"[a-z0-9']+", (kept or "").lower()))
                echoed = bool(kept) and any(
                    len(kept_toks & set(re.findall(r"[a-z0-9']+", prev.lower()))) /
                    max(1, len(kept_toks | set(re.findall(r"[a-z0-9']+", prev.lower())))) >= 0.68
                    for prev in bark_lines
                )
                if kept and not echoed:
                    _deliver_bark_line(kept)
                elif echoed:
                    print(f"[BARK] dropped echoed line for {display_name}: {kept!r}")
                break
        if fallen and len(bark_lines) < 2:
            name = fallen.split(" (")[0].strip()
            known = " (" in fallen or name.lower() not in {"bandit", "guard", "forsworn", "soldier"}
            first = f"{name}?" if known else "No, wait..."
            if not bark_lines:
                _deliver_bark_line(first)
            _deliver_bark_line(_next_direction("loss_tail", (
                "I can still hear you talking.",
                "I kept thinking you'd answer.",
                "I wasn't done talking to you.",
                "Gods, I hate how quiet you are.",
            )) if bark_lines[0] == first else first)
        clean_text = " ".join(bark_lines)

        if not clean_text:
            return json.dumps({"status": "skipped", "reason": "empty_reply"})

        with _ambient_bark_lock:
            _ambient_bark_last[cooldown_key] = time.monotonic()

        audio_vfs, audio_duration = line_audio[0] if line_audio else (None, None)

        # Lightweight memory note (capped, deduplicated; no LLM compression or DM pulse)
        try:
            note_text = f"[Ambient remark in {active_cell}]: {clean_text}"
            st_list = npc_mem.setdefault("short_term", [])
            recent_texts = [
                (m.get("text", "") if isinstance(m, dict) else str(m)).strip()
                for m in st_list[-3:]
            ]
            if note_text not in recent_texts:
                st_list.append({"role": "model", "text": note_text})
                if len(st_list) > 30:
                    npc_mem["short_term"] = st_list[-30:]
                save_memory(world_id, npc_id, npc_mem)
        except Exception as mem_err:
            print(f"[AI CORE WARNING] Failed to save ambient bark memory note for '{npc_id}': {mem_err}")

        if social_beat:
            _npc_mind.safe(mind.delivered_bark, social_id, social_beat[0])
        print(f"[AI CORE BARK] ({effective_mode}) {display_name} in {active_cell}: {clean_text}")
        console.feed(f"{display_name}: {clean_text}", "npc", log=False)

        res_dict = {
            "done": True,
            "status": "ok",
            "bark": True,
            "bark_mode": effective_mode,
            "speaker": display_name,
            "speaker_id": instance_id or npc_id,
            "display_name": display_name,
            "reply": clean_text,
            "subtitle": {"speaker": display_name, "text": bark_lines[0]},
            "sentences": [
                {
                    "speaker": display_name,
                    "speaker_id": instance_id or npc_id,
                    "text": line_text,
                    "loss_reaction": bool(fallen),
                    "combat_solo": combat_solo,
                    "audio_file": line_audio[li][0] or "",
                    "audio_duration": line_audio[li][1] or 0,
                }
                for li, line_text in enumerate(bark_lines)
            ],
        }
        if audio_vfs:
            res_dict["audio_file"] = audio_vfs
        if audio_duration:
            res_dict["audio_duration"] = audio_duration
        return json.dumps(res_dict, ensure_ascii=False)
    finally:
        _radiant_lock.release()

def _player_speak_listeners(nearby_entities, request_data):
    """Who can hear the player and may answer: the one aimed at first, then those who can be
    spoken to (people; creatures only where the game lets them talk), nearest first.

    The O line is written TO the first of them, and the same list decides who answers, so the person spoken to
    is the person who replies (Morrowind's design, 2026-12-05).
    """
    partner_id = str(request_data.get("partner_id") or "").strip().lower()
    target_ref = str(request_data.get("target_ref_id") or "").strip().lower()

    def _aimed(ent):
        if target_ref:
            return str(ent.get("refId") or ent.get("instance_id") or "").strip().lower() == target_ref
        return bool(partner_id) and str(ent.get("id") or ent.get("record_id") or "").strip().lower() == partner_id

    nearby_candidates = []
    if nearby_entities and isinstance(nearby_entities, list):
        for ent in nearby_entities:
            if not isinstance(ent, dict):
                continue
            if ent.get("isDead") is True or ent.get("is_dead") is True or "dead" in str(ent.get("type") or "").lower():
                continue  # a body cannot be spoken to
            ent_type = str(ent.get("type") or ent.get("entity_type") or "").strip()
            ent_id = str(ent.get("id") or ent.get("record_id") or "").strip()
            if not ent_id or ent_id.lower() == "player":
                continue
            # Must be an NPC or creature close enough to be spoken to: 1000 units, 1500 for the one aimed at
            if "npc" in ent_type.lower() or "creature" in ent_type.lower() or ent.get("stats"):
                dist = ent.get("distance", 9999)
                try:
                    dist = float(dist)
                except Exception:
                    dist = 9999.0
                if dist <= 1000 or (dist <= 1500 and _aimed(ent)):
                    c_name = ent.get("name") or ent_id
                    c_stats = ent.get("stats") or {}
                    c_race = ent.get("race") or c_stats.get("race") or ""
                    c_gender = ent.get("gender") or c_stats.get("gender") or "male"
                    c_class = ent.get("class") or c_stats.get("class") or ""
                    nearby_candidates.append({
                        "id": ent_id,
                        "ref_id": str(ent.get("refId") or ent.get("instance_id") or ""),
                        "aimed": _aimed(ent),
                        # Who the line may be said TO: people, and creatures only where the game lets them talk.
                        "addressable": True,
                        "name": c_name,
                        "distance": dist,
                        "race": c_race,
                        "gender": c_gender,
                        "class": c_class,
                        # The NPC's own voice type, the one the game plays the line under.
                        "voice_type": str(ent.get("voice_type") or ent.get("voiceType") or c_stats.get("voice_type") or ""),
                    })

    # Core authority over who may answer the player aloud. Off by default; it is
    # enabled only by SENTIENT_SCENE_AUTHORITY=core. Every other path stays legacy.
    if read_scene_authority(os.environ, ".env") == "core":
        scene_context = request_data.get("_canonical_context")
        core_decision = scene_context.get("core_scene") if isinstance(scene_context, dict) else None
        nearby_candidates, gate_reason = gate_addressees(nearby_candidates, core_decision)
        print(f"[SENTIENT CORE AUTHORITY] player_speak: {gate_reason}")
    # CREATURE_SPEECH: creatures that may not talk are never spoken to and never answer aloud.
    try:
        from sentient_core import gameplay as _gameplay
        nearby_candidates = _gameplay.filter_speaking_actors(nearby_candidates)
    except Exception as e_talk:
        print(f"[AI PLAYER SPEAK] creature speech filter skipped: {e_talk}")
    nearby_candidates.sort(key=lambda c: (0 if c.get("addressable") else 1, 0 if c.get("aimed") else 1, c["distance"]))
    return nearby_candidates



def _pose_actor_flags(world_id):
    """{id: actor} from the live pose feed, which carries the game's own creature flag for every actor."""
    out = {}
    try:
        paths = []
        try:
            paths.append(os.path.join(os.path.dirname(get_world_dir(world_id)), ".live_pose.json"))
        except Exception as dir_err:
            print(f"[AI CORE ERROR] Creature flags: no world folder for {world_id}: {dir_err}")
        if "_LIVE_MAP_DATA" in globals():
            paths.append(os.path.join(str(globals()["_LIVE_MAP_DATA"]), "worlds", ".live_pose.json"))
        for pth in paths:
            if os.path.isfile(pth):
                with open(pth, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                for a in (data.get("actors") or []) if isinstance(data, dict) else []:
                    if isinstance(a, dict) and a.get("id"):
                        out[str(a["id"]).lower().replace("0x", "").lstrip("0") or "0"] = a
                break
    except Exception as pose_err:
        print(f"[AI CORE ERROR] Creature flags: could not read the pose feed: {pose_err}")
    return out


def _tag_pose_creatures(world_id, entities):
    """The plugin may send a skeever as a plain NPC; the pose feed knows it is a creature. Mark it so it gets a
    creature's personality and voice (creatures still talk), not a 'Nord citizen' one."""
    flags = _pose_actor_flags(world_id)
    if not flags:
        return
    for ent in entities or []:
        if not isinstance(ent, dict):
            continue
        for k in ("refId", "instance_id", "id", "formId"):
            key = str(ent.get(k) or "").lower().replace("0x", "").lstrip("0")
            a = flags.get(key) if key else None
            if a is not None:
                if a.get("creature"):
                    ent["type"] = "Creature"
                    ent["entityType"] = "creature"
                    if not ent.get("race"):
                        ent["race"] = str(ent.get("name") or "creature").split(" (")[0]
                break


def _drop_own_name(line, speaker):
    """'Keep your wits about you, Brenuin...' said BY Brenuin: drop the speaker's own name used as an address."""
    first = re.split(r"[\s(]", str(speaker or "").strip(), maxsplit=1)[0]
    if len(first) < 3 or not line:
        return line
    n = re.escape(first)
    out = re.sub(rf",\s*{n}\b\s*(?=[.!?â€¦]|$)", "", line)
    out = re.sub(rf"^{n}\s*,\s*", "", out)
    out = re.sub(rf",\s*{n}\s*,", ",", out)
    if out != line:
        print(f"[AI CORE BARK] {speaker} said their own name to nobody; removed it: {line!r}")
    return out.strip() or line

# Capability v6 is explicit. Prior installed DLLs use the legacy two-line
# response below; the new native controller never silently downgrades a batch.
_AUTO_BATCH_RECENT = {}

def _cloud_auto_batch(api_key, model_name, world_id, request_data, p_data):
    from sentient_core.auto_talk_batch import Actor, BatchError, generate_batch, auto_json_schema
    try:
        if request_data.get("prompt") != "__AUTO_SPEAK__":
            raise BatchError("unsupported Auto Talk capability")
        if LLM_CONFIG.get("provider") not in ("gemini", "openrouter"):
            raise BatchError("Auto Talk requires the selected cloud provider")
        ids = request_data.get("auto_talk_actor_ids")
        if not isinstance(ids, list) or not 2 <= len(ids) <= 5 or any(not isinstance(x, str) or not re.fullmatch(r"[0-9a-fA-F]{8}", x) or x == "00000000" for x in ids):
            raise BatchError("requires 2-5 exact native actor references")
        refs = [x.casefold() for x in ids]
        if len(set(refs)) != len(refs) or request_data.get("auto_talk_turns") != 2*(len(refs)+1):
            raise BatchError("duplicate Auto Talk references or wrong turn count")
        nearby = request_data.get("nearby_entities") or []
        candidates = _player_speak_listeners(nearby, request_data)
        chosen = []
        for ref in refs:
            raw = [e for e in nearby if isinstance(e, dict) and str(e.get("refId") or e.get("instance_id") or "").casefold() == ref]
            matches = [c for c in candidates if str(c.get("ref_id") or "").casefold() == ref and c.get("addressable")]
            if len(raw) != 1 or len(matches) != 1 or "npc" not in str(raw[0].get("type") or raw[0].get("entity_type") or "").casefold():
                raise BatchError("unavailable or ambiguous live NPC reference")
            chosen.append(matches[0])
        name = str(p_data.get("name") or "").strip()
        place = str(request_data.get("active_cell") or p_data.get("cell") or "").strip()
        if not name or not place:
            raise BatchError("missing observed player or cell")
        token = lore_check._attested_token()
        structured = _le_known_structured_model(model_name)
        if LLM_CONFIG.get("provider") == "openrouter" and not structured:
            raise BatchError("Auto Talk requires an explicit zero-price OpenRouter route")
        cast = [Actor(name, "player", str(p_data.get("class") or ""), (str(p_data.get("race") or ""),))]
        for actor, ref in zip(chosen, refs):
            role = _le_public_role(actor["id"]) if structured else str(actor.get("class") or "")
            cast.append(Actor(str(actor["name"]), ref, role, (str(actor.get("race") or ""),)))
        key = (world_id, place, tuple(refs))
        recent = _AUTO_BATCH_RECENT.get(key, ())
        def invoke(system, user):
            extra = {"response_schema": auto_json_schema(cast), "response_mime_type": "application/json"} if structured else {}
            return call_gemini_api(api_key, model_name, system, [{"role": "user", "text": user}],
                                   max_tokens=max(850,180*len(cast)*2), fallback_model=None, should_stop=game_ipc.stream_broken, **extra)
        direction = "Combat is happening right now; speak urgently." if request_data.get("in_combat") else ""
        if structured and not request_data.get("in_combat"):
            direction += " "+_le_positive_affordance(cast[1].role, place, auto=True, peer_roles=[a.role for a in cast[2:]])
        if structured:
            direction += (" No current inventory/catalog, room occupancy, room availability, booking patterns, rush-hour schedule or tariff supplied. Use questions, advice, opinions and conditional possibilities rather than pretending a service is available. "
                          "The player may ask how a local thinks, what they prefer or what they recommend; each NPC should add a distinct viewpoint.")
        # Every semantic failure rejects the whole batch in the same bounded
        # provider retry budget; never trim one turn and claim six succeeded.
        def validate_rows(rows):
            for row in rows:
                if structured and (_le_unverified_service_claim(row["text"], request_data) or _le_unattested_incident(row["text"])):
                    raise BatchError("unverified stock, tariff, room, sensory or recent incident claim")
                if not row["is_player"]:
                    clean = lore_check.validate(row["text"], row["speaker"], world_id, request_data)
                    if " ".join(clean.split()) != " ".join(row["text"].split()):
                        raise BatchError("lore validator rejected an Auto Talk turn")
        rows = generate_batch(invoke, "Skyrim, Fourth Era", place, cast, recent=recent,
                              direction=direction, validate_rows=validate_rows, structured=structured)
        if lore_check._attested_token() != token or game_ipc.stream_broken():
            raise BatchError("lore or request changed during Auto Talk")
        # Optional voice only AFTER whole-batch identity and lore acceptance.
        # No durable speech/action memory is committed before a native receipt.
        if request_data.get("voice_enabled", True) and sentient_voice.VOICE_CONFIG.get("enabled", False):
            by_ref = dict(zip(refs, chosen))
            for index, row in enumerate(rows):
                req_id = f"{request_data.get('request_id', '')}_auto{index}"
                try:
                    if row["is_player"]:
                        audio = sentient_voice.generate_player_speech(row["text"], name, p_data.get("race") or "", p_data.get("gender") or "male", req_id)
                    else:
                        npc = by_ref[row["speaker_id"]]
                        audio = sentient_voice.generate_npc_speech(text=row["text"], npc_name=npc["name"],
                            race=npc.get("race") or "", gender=npc.get("gender") or "male",
                            voice_type=npc.get("voice_type"), npc_id=npc["id"], req_id=req_id)
                    if audio:
                        row["audio_file"] = audio
                        duration = sentient_voice.get_audio_duration_seconds(audio)
                        if duration:
                            row["audio_duration"] = duration
                except Exception as exc:
                    print(f"[AUTO TALK] optional voice failed: {exc}")
        if lore_check._attested_token() != token or game_ipc.stream_broken():
            raise BatchError("lore or request changed before Auto Talk delivery")
        # Anti-repeat is process-only, scoped to the exact world/cell/cast.
        # These are prior generated words, not proof that the HUD showed them.
        if len(_AUTO_BATCH_RECENT) >= 64 and key not in _AUTO_BATCH_RECENT:
            _AUTO_BATCH_RECENT.pop(next(iter(_AUTO_BATCH_RECENT)))
        _AUTO_BATCH_RECENT[key] = tuple(row["text"] for row in rows)
        batch_id = _le_register_hud_rows(world_id, rows, "auto", chosen)
        return json.dumps({"done": True, "status": "ok", "mode": "player_speak", "auto_talk_lines": rows, "hud_batch_id":batch_id})
    except Exception as exc:
        print(f"[AUTO TALK ERROR] {exc}")
        return json.dumps({"done": True, "status": "error", "error": str(exc), "mode": "player_speak"})

def handle_player_speak(api_key, model_name, world_id, request_data, custom_sys_prompt=""):
    print("[AI PLAYER SPEAK] Generating spoken out loud character dialogue...")
    p_data = request_data.get("player_data") or {}
    if not p_data or not isinstance(p_data, dict):
        world_dir = get_world_dir(world_id)
        env_p = os.path.join(world_dir, "environment.json")
        if os.path.exists(env_p):
            try:
                with open(env_p, 'r', encoding='utf-8') as f:
                    p_data = json.load(f).get("player", {})
            except Exception:
                pass

    if "auto_talk_turns" in request_data:
        # Explicit selected-local compatibility only; cloud errors never become legacy.
        if LLM_CONFIG.get("provider") == "local":
            ids = request_data.get("auto_talk_actor_ids")
            if request_data.get("auto_talk_turns") != 6 or request_data.get("prompt") != "__AUTO_SPEAK__" or not isinstance(ids, list) or len(ids) != 2 or any(not isinstance(x, str) or not re.fullmatch(r"[0-9a-fA-F]{8}", x) for x in ids) or ids[0].casefold() == ids[1].casefold():
                return json.dumps({"done": True, "status": "error", "error": "invalid local Auto Talk capability"})
            allowed = {x.casefold() for x in ids}
            legacy = dict(request_data)
            legacy.pop("auto_talk_turns")
            legacy.pop("auto_talk_actor_ids")
            legacy["nearby_entities"] = [e for e in request_data.get("nearby_entities", []) if isinstance(e, dict) and str(e.get("refId") or e.get("instance_id") or "").casefold() in allowed]
            result = json.loads(handle_player_speak(api_key, model_name, world_id, legacy, custom_sys_prompt))
            result["auto_talk_legacy_local"] = True
            return json.dumps(result)
        return _cloud_auto_batch(api_key, model_name, world_id, request_data, p_data)

    p_name = p_data.get("name", "Traveler")
    p_race = _race_or_missing(p_data.get("race"), "p_data line4888")
    p_gender = _field_or_missing(p_data.get("gender"), "gender", "p_data line4899")
    active_cell = request_data.get("active_cell") or p_data.get("cell", PROFILE.default_region)
    def progress(message):
        console.feed(message, "quiet", log=False)
        game_ipc.emit_stream_event({"progress": message})

    progress(f"Preparing {p_name}'s line...")
    nearby_entities = request_data.get("nearby_entities") or []
    _tag_pose_creatures(world_id, nearby_entities)
    _fight_on = bool(request_data.get("in_combat") or (p_data.get("in_combat") if isinstance(p_data, dict) else False)
                     or any(isinstance(e, dict) and (e.get("in_combat") or e.get("inCombat")) for e in nearby_entities))
    if not _fight_on:
        try:
            _recent = [str(a) for a in (load_action_log(world_id).get("short_term") or [])[-4:]]
            _fight_on = any("entered combat" in a for a in _recent) and not any("left combat" in a or "won the fight" in a for a in _recent)
        except Exception as fight_err:
            print(f"[AI CORE ERROR] Fight check: could not read recent events: {fight_err}")
    _fight_line = ("A FIGHT IS HAPPENING RIGHT NOW. Whoever answers is in it or watching it: a short, urgent reply "
                   "about the fight, in their own nature.\n\n") if _fight_on else ""
    # Pick who hears the line before writing it, so it is said TO them; step 5 lets the same person answer.
    nearby_candidates = _player_speak_listeners(nearby_entities, request_data)
    listener = nearby_candidates[0] if nearby_candidates and nearby_candidates[0].get("addressable") else None

    user_prompt = (request_data.get("prompt") or "").strip()
    is_custom_input = bool(
        user_prompt 
        and user_prompt != "__AUTO_SPEAK__" 
        and not user_prompt.startswith("__")
        and not user_prompt.lower().startswith("speak ")
        and not user_prompt.lower().startswith("reflect on")
        and not user_prompt.lower().startswith("ask ")
    )

    if is_custom_input:
        speech_text = user_prompt
    else:
        safe_name = re.sub(r'[^a-zA-Z0-9_]', '_', p_name)
        player_id = f"player_{safe_name}"
        player_mem = load_memory(world_id, player_id)
        action_log = load_action_log(world_id)
        quest_log = load_quest_log(world_id)

        # Retrieve or seed player's personality and long-term goals
        player_pers_summary = ""
        player_pers_goals = ""
        db = open_db(world_id)
        if db:
            cursor = db.cursor()
            try:
                cursor.execute("SELECT personality_summary, long_term_goals FROM character_personality WHERE world_id = ? AND npc_id = ? AND initialized = 1;", (world_id, player_id))
                row = cursor.fetchone()
                if row and row[0]:
                    player_pers_summary = row[0]
                    player_pers_goals = row[1] or ""
                else:
                    p_class = p_data.get("class", "Adventurer")
                    player_pers_summary = f"{p_name} is an observant, inquisitive {p_race} {p_class} {LORE.PLAYER_JOURNEY}."
                    player_pers_goals = LORE.PLAYER_GOALS.format(p_class=p_class)
                    cursor.execute("""INSERT OR REPLACE INTO character_personality 
                                     (world_id, npc_id, personality_summary, long_term_goals, initialized) 
                                     VALUES (?, ?, ?, ?, 1)""", 
                                   (world_id, player_id, player_pers_summary, player_pers_goals))
                    db.commit()
            except Exception as e:
                print(f"[AI CORE ERROR] Failed to query/seed player personality: {e}")
            db.close()

        p_data["personality_summary"] = player_pers_summary
        p_data["long_term_goals"] = player_pers_goals

        # Build enriched nearby descriptions with mutual memory / recent interactions
        nearby_descriptions = []
        listener_history = ""
        if nearby_entities and isinstance(nearby_entities, list):
            for ent in nearby_entities:
                if not isinstance(ent, dict):
                    continue
                ent_name = ent.get("name") or ent.get("id") or ""
                ent_id = str(ent.get("id") or "").strip()
                if not ent_name or ent_name.lower() in [p_name.lower(), "player"]:
                    continue
                dist = ent.get("distance", 999)
                try:
                    dist = int(float(dist))
                except Exception:
                    dist = 999
                
                # Player observes nearby people and retains their own memory, not
                # the private thoughts/history of every nearby actor.
                nearby_descriptions.append(f"- {ent_name} (~{dist} units away)")

        if _fight_on:
            nearby_descriptions.insert(0, "- A FIGHT IS HAPPENING RIGHT NOW. Speak like someone in the middle of it: short, urgent, about the fight.")
        cell_context = {
            "active_cell": active_cell,
            "nearby_entities": nearby_entities,
            "nearby_descriptions": nearby_descriptions,
            # The person the line is said to (None when nobody close enough can be spoken to).
            "addressee": dict(listener, history=listener_history) if listener else None,
        }

        prompt = prompt_generator.build_player_spoken_prompt(p_data, player_mem, cell_context, action_log, quest_log)
        prompt_generator.write_prompt_logic_info(world_id, "Player Spoken Dialogue", player_mem.get("short_term", []), prompt)

        reply = call_gemini_api(api_key, model_name, prompt, player_mem.get("short_term", []), max_tokens=150)
        reply = clean_utf8_to_ansi(reply)
        if not reply:
            return json.dumps({"done": True, "status": "error", "error": "local model returned empty player speech content"})
        reply = clean_player_speech_text(reply)
        reply = strip_memory_markdown(reply)
        reply = reply.strip('"\'')
        _leak = re.match(r'^\s*(?:I\s+(?:said|say)\s+(?:aloud|out\s+loud)|said\s+aloud)\s*:\s*', reply, flags=re.IGNORECASE)
        if _leak:
            print(f"[AI PLAYER SPEAK] Model copied a memory prefix into the line; removed it: {reply[:80]!r}")
            reply = reply[_leak.end():].strip().strip('"\'')
        speech_text = reply

    # 1. Synthesize 3D audio in the player's voice
    progress(f"Voicing {p_name}'s line...")
    audio_vfs = None
    try:
        if sentient_voice.VOICE_CONFIG.get("enabled", False) and speech_text:
            audio_vfs = sentient_voice.generate_player_speech(speech_text, p_name, p_race, p_gender, request_data.get("request_id", ""))
    except Exception as v_err:
        print(f"[AI VOICE WARNING] Player spoken voice synthesis failed: {v_err}")

    # 2. Distribute overheard dialogue to ALL nearby NPCs' memories!
    distribute_proximity_overhearing(
        world_id=world_id,
        nearby_entities=nearby_entities,
        exclude_ids=["player"],
        dialogue_entry_text=f"[Overheard {p_name} say aloud in {active_cell}]: \"{speech_text}\"",
        max_dist=1200.0,
        event_desc=f"{p_name} speaking aloud in {active_cell}"
    )

    # 3. Record in global action log
    try:
        action_log = load_action_log(world_id)
        action_log["short_term"].append(f"{p_name} spoke aloud in {active_cell}: \"{speech_text}\"")
        save_action_log(world_id, action_log)
    except Exception as e_act:
        print(f"[AI CORE ERROR] Failed to log spoken action event: {e_act}")

    # 4. Save to player's memory
    save_player_dialogue_memory(world_id, p_name, "model", speech_text)  # plain words: a prefix here got copied into new lines

    # 5. Dynamic nearby NPC reaction evaluation (Hub / Area mode). nearby_candidates was picked before the line
    # was written (_player_speak_listeners), so the person the player spoke to answers first.
    selected = _reaction_candidate(nearby_candidates, listener, speech_text) if nearby_candidates else None
    if selected is not None:
        progress("Finding a nearby NPC to answer...")
        eval_candidates = [selected]
        listener = selected
        # Same-named NPCs get distinct labels ("Guard #2"), so the answer names one person, and that person's ref
        # goes back to the game as speaker_id: the NPC whose voice is cloned is the NPC who speaks. By name alone
        # the daemon cloned the voice of one same-named NPC and the game played the line on another (Fallout 3,
        # Megaton's church, 2026-12-05: four "Child of Atom", so a man spoke with a woman's voice).
        name_totals, name_seen = {}, {}
        for c in eval_candidates:
            key = str(c["name"]).lower()
            name_totals[key] = name_totals.get(key, 0) + 1
        for c in eval_candidates:
            key = str(c["name"]).lower()
            if name_totals[key] > 1:
                name_seen[key] = name_seen.get(key, 0) + 1
                c["label"] = f"{c['name']} #{name_seen[key]}"
            else:
                c["label"] = c["name"]

        cand_profiles = []
        for c in eval_candidates:
            c_summary, c_goals = get_or_create_personality(api_key, model_name, world_id, c["id"], c["name"], "NPC")
            c_mem = load_memory(world_id, c["id"])
            c_recent = []
            for m in c_mem.get("short_term", [])[-3:]:
                txt = m.get("text", "") if isinstance(m, dict) else str(m)
                if txt:
                    clean_m = re.sub(r'\s+', ' ', txt).strip()
                    if len(clean_m) > 90:
                        clean_m = clean_m[:87] + "..."
                    c_recent.append(clean_m)
            
            recent_str = "; ".join(c_recent[:2]) if c_recent else "No recent interactions."
            profile_lines = (
                f"- Name: {c['label']} ({str(c.get('gender') or 'unknown').capitalize()}, Race: {_race_or_missing(c['race'], c['label'])}, Class: {_field_or_missing(c['class'], 'class', c['label'])}, Distance: {int(c['distance'])} units)\n"
                f"  * Personality & Mindset: {c_summary or 'A local resident living their life.'}\n"
                f"  * Motivations & Goals: {c_goals or 'Carry out their craft and prosper.'}\n"
                f"  * Shared History with {p_name}: {recent_str}"
            )
            cand_profiles.append(profile_lines)

        candidates_str = "\n".join(cand_profiles)

        # The line was said TO the first listener, so that person is the one who answers.
        addressed_rule = (
            f"- {p_name} said this TO {listener.get('label') or listener['name']}, so {listener.get('label') or listener['name']} is the one who answers, unless that makes no sense.\n"
            if listener and eval_candidates and eval_candidates[0] is listener else ""
        )
        eval_prompt = (
            f"You are {LORE.REACTION_SYSTEM}.\n"
            f"Location: {active_cell}\n"
            f"The player '{p_name}' ({p_race}) just spoke aloud{' in the middle of a fight' if _fight_on else ' in a relaxed, conversational manner'}:\n"
            f"\"{speech_text}\"\n\n"
            f"{_fight_line}"
            f"The following characters are nearby within earshot, each with their own personality, goals, and history with {p_name}:\n"
            f"{candidates_str}\n\n"
            f"Instructions:\n"
            f"- A nearby listener must answer or acknowledge what {p_name} said aloud.\n"
            f"{addressed_rule}"
            f"- CRITICAL PERSPECTIVE RULE: You are generating the dialogue of the RESPONDING NPC speaking TO the player '{p_name}'. The responding character is an established local resident speaking from THEIR own persona, trade, and life. They MUST NOT speak as '{p_name}', must NOT call themselves '{p_name}', must NOT act like a visiting explorer, and must speak directly to '{p_name}'!\n"
            f"- LIVING, RELAXED & EVOLVING CHARACTERS: Characters are living, breathing beings allowed to relax, live, and respond naturally. If a character was treated kindly, given gold/gifts, bartered with, or spoken to respectfully by {p_name}, they MUST respond with warmth, hospitality, friendship, or welcoming camaraderie rather than hostility or paranoid suspicion!\n"
            f"- HUMAN LIMITS & CONVERSATIONAL CURIOSITY: Characters have personal agency and realistic limits. If they've already received plenty of coin or repeated gifts, they politely acknowledge it, suggest relaxing, or steer the conversation to their craft, local gossip, or the history of their establishment.\n"
            f"- GOALS & OCCUPATION: Incorporate their personal goals, trades, or crafts naturally into their responses (e.g. an artisan mentioning their work, a merchant offering friendly advice, a citizen enjoying a moment of rest).\n"
            f"- Only actively hostile enemies, aggressive creatures, or hardened criminals should give cold or aggressive rebukes.\n"
            f"{LORE.REACTION_LORE_RULE}"
            f"- Keep the dialogue concise (1-2 spoken sentences max).\n"
            f"- The first listed listener should answer unless another listed character is clearly better suited. Do not output NONE while a listener is in earshot.\n"
            f"- If one character replies, output strictly in this format:\n"
            f"RESPONDING_NPC: <Exact Name of the NPC>\n"
            f"REPLY: <Their spoken dialogue>\n"
        )

        try:
            eval_reply = call_gemini_api(api_key, model_name, eval_prompt, [], max_tokens=150)
            eval_reply = str(eval_reply or "").strip()
            print(f"[AI PLAYER SPEAK] reaction evaluation: {eval_reply[:180]!r}")

            if listener and not re.search(r'REPLY\s*:', eval_reply, re.IGNORECASE):
                progress(f"Asking {listener['name']} to answer directly...")
                direct_prompt = (
                    f"You are {listener['name']}, a {_race_or_missing(listener.get('race'), 'listener line5159')} "
                    f"{listener.get('class') or 'resident'} in {active_cell}.\n"
                    f"{p_name} just said to you: \"{speech_text}\"\n"
                    "Answer the player's remark directly in one or two natural spoken sentences. "
                    "Speak only as this NPC, with no labels, narration, or formatting."
                )
                direct_reply = call_gemini_api(api_key, model_name, direct_prompt, [], max_tokens=120)
                direct_reply = clean_dialogue_text(clean_utf8_to_ansi(direct_reply or ""), listener['name'], world_id)
                if direct_reply:
                    eval_reply = f"RESPONDING_NPC: {listener.get('label') or listener['name']}\nREPLY: {direct_reply}"
            
            resp_npc_match = re.search(r'RESPONDING_NPC\s*:\s*(.+)', eval_reply, re.IGNORECASE)
            reply_match = re.search(r'REPLY\s*:\s*(.+)', eval_reply, re.IGNORECASE | re.DOTALL)
            if resp_npc_match and reply_match:
                cand_name = resp_npc_match.group(1).strip()
                npc_text = reply_match.group(1).strip()
                npc_text = clean_dialogue_text(npc_text, cand_name, world_id)
                npc_text = strip_memory_markdown(npc_text)
                npc_text = npc_text.strip('"\'')
                
                matched_cand = resolve_roster_speaker(cand_name, eval_candidates)
                if matched_cand is None:
                    print(f"[NPC ROSTER] rejected unknown or ambiguous responding NPC: {cand_name!r}")

                if matched_cand and npc_text:
                    progress(f"Voicing {matched_cand['name']}'s answer...")
                    # Save reply to the responding NPC's memory
                    try:
                        c_mem = load_memory(world_id, matched_cand["id"])
                        c_mem["short_term"].append({"role": "user", "text": f"{p_name} said aloud: \"{speech_text}\""})
                        c_mem["short_term"].append({"role": "model", "text": npc_text})
                        handle_compression(api_key, model_name, world_id, matched_cand["id"], c_mem, False)
                        save_memory(world_id, matched_cand["id"], c_mem)
                    except Exception as e_mem:
                        print(f"[AI CORE ERROR] Failed to save NPC spoken reply to memory: {e_mem}")

                    # Distribute NPC response to all other nearby bystanders within earshot
                    distribute_proximity_overhearing(
                        world_id=world_id,
                        nearby_entities=nearby_entities,
                        exclude_ids=["player", matched_cand["id"], matched_cand["name"]],
                        dialogue_entry_text=f"[Overheard {matched_cand['name']} reply to {p_name} in {active_cell}]: \"{npc_text}\"",
                        max_dist=1200.0,
                        event_desc=f"{matched_cand['name']} replying to {p_name} in {active_cell}"
                    )

                    # Update player's memory with the NPC's reply
                    save_player_dialogue_memory(world_id, p_name, "user", f"{matched_cand['name']} replied to me: \"{npc_text}\"")

                    # Save to global action log
                    try:
                        action_log = load_action_log(world_id)
                        action_log["short_term"].append(f"{matched_cand['name']} replied aloud to {p_name}: \"{npc_text}\"")
                        save_action_log(world_id, action_log)
                    except Exception as e_act:
                        print(f"[AI CORE ERROR] Failed to log NPC spoken reply event: {e_act}")

                    # Generate NPC voice
                    npc_audio_vfs = None
                    try:
                        if sentient_voice.VOICE_CONFIG.get("enabled", False) and npc_text:
                            req_id_npc = f"{request_data.get('request_id', '')}_npc"
                            cand_is_creature = (
                                "creature" in str(matched_cand.get("type") or "").lower()
                                or str(matched_cand.get("gender") or "").lower() == "creature"
                            )
                            npc_audio_vfs = sentient_voice.generate_npc_speech(
                                text=npc_text,
                                npc_name=matched_cand["name"],
                                race=matched_cand["race"],
                                gender=matched_cand["gender"],
                                creature_key=(str(matched_cand.get("id") or "").split("#", 1)[0] if cand_is_creature else None),
                                creature_type=(matched_cand.get("creature_type") or None) if cand_is_creature else None,
                                voice_type=matched_cand.get("voice_type"),
                                npc_id=str(matched_cand.get("id") or "").split("#", 1)[0] or None,
                                req_id=req_id_npc
                            )
                    except Exception as v_err:
                        print(f"[AI VOICE WARNING] Responding NPC voice synthesis failed: {v_err}")

                    print(f"[AI CORE SPOKEN] '{matched_cand['name']}' responded aloud to '{p_name}': \"{npc_text}\"")
                    console.feed(f"{p_name}: {speech_text}", "player", log=False)
                    console.feed(f"{matched_cand['name']}: {npc_text}", "npc", log=False)
                    res_dict = {
                        "done": True,
                        "player_text": speech_text,
                        "player_audio_file": audio_vfs,
                        "reply": npc_text,
                        "display_name": matched_cand["name"],
                        # The exact NPC (ref), so the game plays the line on the one whose voice was cloned.
                        "speaker_id": matched_cand.get("ref_id") or matched_cand["id"],
                        "audio_file": npc_audio_vfs,
                        "subtitle": {"speaker": matched_cand["name"], "text": npc_text},
                        "mode": "player_speak"
                    }
                    if audio_vfs:
                        p_dur = sentient_voice.get_audio_duration_seconds(audio_vfs)
                        if p_dur and p_dur > 0:
                            res_dict["player_audio_duration"] = p_dur
                    if npc_audio_vfs:
                        npc_dur = sentient_voice.get_audio_duration_seconds(npc_audio_vfs)
                        if npc_dur and npc_dur > 0:
                            res_dict["audio_duration"] = npc_dur
                    return json.dumps(res_dict)
        except Exception as e_eval:
            print(f"[AI CORE ERROR] Dynamic NPC speech reaction evaluation failed: {e_eval}")

    if not nearby_candidates:
        progress("No NPC is close enough to answer.")
    else:
        progress("No NPC answer was generated; try again.")
    console.feed(f"{p_name}: {speech_text}", "player")
    res_dict = {
        "done": True,
        "reply": speech_text,
        "display_name": p_name,
        "player_audio_file": audio_vfs,
        "subtitle": {"speaker": p_name, "text": speech_text},
        "mode": "player_speak"
    }
    if audio_vfs:
        res_dict["audio_file"] = audio_vfs
        p_dur = sentient_voice.get_audio_duration_seconds(audio_vfs)
        if p_dur and p_dur > 0:
            res_dict["player_audio_duration"] = p_dur
    return json.dumps(res_dict)

def resolve_item_name(world_id, item_id):
    if not item_id:
        return ""
    if str(item_id).lower() in ["gold_001", "gold"]:
        return "Gold"
    # 1. Check SQLite game_database
    db = open_db(world_id)
    if db:
        try:
            cursor = db.cursor()
            cursor.execute("SELECT name FROM game_database WHERE LOWER(id) = LOWER(?);", (str(item_id),))
            row = cursor.fetchone()
            if row and row[0]:
                return row[0]
        except Exception:
            pass
        finally:
            db.close()
    # 2. Check environment.json player or target inventory
    try:
        env_path = os.path.join(get_world_dir(world_id), "environment.json")
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8", errors="ignore") as ef:
                edata = json.load(ef)
                for it in edata.get("player", {}).get("inventory", []):
                    if it.get("id", "").lower() == str(item_id).lower():
                        return it.get("name", "")
                for it in edata.get("target", {}).get("inventory", []):
                    if it.get("id", "").lower() == str(item_id).lower():
                        return it.get("name", "")
    except Exception:
        pass
    # 3. Formatted fallback
    clean = str(item_id).replace("_", " ")
    return re.sub(r'\b\w', lambda m: m.group(0).upper(), clean)

def clean_dialogue_text(text, npc_name, world_id):
    if not text:
        return ""
    text = _npc_mind.clean_spoken(npc_name, text)  # npc-engine: broken-off self-introductions
    
    # 0. Strip leading speaker name prefixes including parenthesized roles ("Name (Guard): ", "[Name]: ", repeated)
    if npc_name:
        escaped_npc = re.escape(str(npc_name).strip())
        text = re.sub(rf'^(?:\s*\[?{escaped_npc}\]?\s*:\s*)+', '', text, flags=re.IGNORECASE)
        base_npc = re.sub(r'\s*\([^)]*\)\s*', ' ', str(npc_name)).strip()
        if base_npc and base_npc.lower() != str(npc_name).strip().lower():
            text = re.sub(rf'^(?:\s*\[?{re.escape(base_npc)}\]?\s*:\s*)+', '', text, flags=re.IGNORECASE)
    text = re.sub(r'^(?:\s*\[?[A-Za-z][A-Za-z0-9_\'\s().-]{1,64}\]?\s*:\s*)+', '', text)

    # 1. Remove @ and # (topic markers)
    text = text.replace('@', '').replace('#', '')
    
    # 2. Remove standalone case-insensitive "link" or "[link]" or "link "
    text = re.sub(r'\b[Ll]ink\b', '', text)
    text = text.replace('[]', '')
    
    # 3. Replace player placeholders (case-insensitive)
    try:
        p_name, p_race, _, p_class, p_faction = load_player_status_from_env_json(world_id)
        if not p_faction or p_faction == "None":
            p_faction = "No faction"
    except Exception:
        p_name, p_race, p_class, p_faction = "the player", "wanderer", "survivor", "none"
        
    text = re.sub(r'%pcname\b', p_name, text, flags=re.IGNORECASE)
    text = re.sub(r'%pcclass\b', p_class, text, flags=re.IGNORECASE)
    text = re.sub(r'%pcrace\b', p_race, text, flags=re.IGNORECASE)
    text = re.sub(r'%pcfaction\b', p_faction, text, flags=re.IGNORECASE)
    
    # 4. Replace NPC placeholders
    text = re.sub(r'%name\b', npc_name, text, flags=re.IGNORECASE)
    text = re.sub(r'%class\b', "commoner", text, flags=re.IGNORECASE)
    text = re.sub(r'%race\b', "native", text, flags=re.IGNORECASE)
    text = re.sub(r'%faction\b', "faction", text, flags=re.IGNORECASE)
    text = re.sub(r'%rank\b', "rank", text, flags=re.IGNORECASE)
    
    # 5. Clean up spacing and trailing punctuation
    text = re.sub(r'\s+', ' ', text)
    text = text.strip()
    if text.startswith('"') and text.endswith('"') and len(text) > 2:
        text = text[1:-1].strip()
    return text

def clean_player_speech_text(text):
    if not text:
        return ""
    # 1. If text contains both Internal Monologue and Spoken Dialogue, extract only Spoken Dialogue
    spoken_match = re.search(r'(?:Spoken Dialogue|Spoken|Out Loud|Dialogue)\s*:\s*(.*)', text, flags=re.IGNORECASE | re.DOTALL)
    if spoken_match:
        text = spoken_match.group(1).strip()
    else:
        # Strip any leading Internal Monologue or Thinking blocks
        text = re.sub(r'(?:Internal Monologue|Inner Thoughts?|Thoughts?|Thinking)\s*:\s*.*?(?=(?:Spoken Dialogue|Spoken|Out Loud|Dialogue)\s*:|$)', '', text, flags=re.IGNORECASE | re.DOTALL).strip()
    
    # Strip <thought>...</thought> tags if any
    text = re.sub(r'<thought>.*?</thought>', '', text, flags=re.DOTALL | re.IGNORECASE).strip()
    
    # Strip any bracketed labels like [Thoughts], [Spoken], [Player], etc.
    text = re.sub(r'\[\s*(?:Thoughts?|Player|Spoken|Internal Monologue)?\s*:?\s*\]?', '', text, flags=re.IGNORECASE).strip()
    
    # Strip any remaining labels at the start
    text = re.sub(r'^(?:Internal Monologue|Inner Thoughts?|Thoughts?|Thinking|Spoken Dialogue|Spoken|Dialogue)\s*:\s*', '', text, flags=re.IGNORECASE).strip()
    
    # Strip markdown asterisks and parentheticals like *grumbles*, (chuckles)
    text = re.sub(r'\*[^*]+\*', '', text).strip()
    text = re.sub(r'\([^)]+\)', '', text).strip()
    text = text.strip('"\'')
    return text.strip()

def format_compact_json(obj, indent=2, level=0):
    """
    Formats JSON data with clean, compact inline formatting for short dicts and array items,
    reducing vertical line height dramatically while preserving human readability.
    """
    if isinstance(obj, (int, float, bool, type(None))):
        return json.dumps(obj)
    if isinstance(obj, str):
        return json.dumps(obj, ensure_ascii=False)

    ind = " " * (indent * level)
    ind_next = " " * (indent * (level + 1))

    if isinstance(obj, dict):
        if not obj:
            return "{}"
        is_simple = len(obj) <= 4 and all(not isinstance(v, (dict, list)) for v in obj.values())
        if is_simple:
            compact_str = "{ " + ", ".join(f'"{k}": {json.dumps(v, ensure_ascii=False)}' for k, v in obj.items()) + " }"
            if len(compact_str) <= 100:
                return compact_str

        items = []
        for k, v in obj.items():
            val_str = format_compact_json(v, indent, level + 1)
            items.append(f'{ind_next}"{k}": {val_str}')
        return "{\n" + ",\n".join(items) + "\n" + ind + "}"

    if isinstance(obj, list):
        if not obj:
            return "[]"
        items = [format_compact_json(item, indent, level + 1) for item in obj]
        all_inline = all("\n" not in item for item in items)
        if all_inline and sum(len(item) for item in items) <= 80:
            return "[ " + ", ".join(items) + " ]"

        return "[\n" + ",\n".join(f"{ind_next}{item}" for item in items) + "\n" + ind + "]"

    return json.dumps(obj, ensure_ascii=False)

def is_world_dir_populated(target_dir):
    """Return True only when legacy memory/world data (not merely an empty canonical DB) exists."""
    if not os.path.exists(target_dir):
        return False
    npc_dir = os.path.join(target_dir, "NPCs")
    if os.path.exists(npc_dir):
        try:
            if any(os.path.isdir(os.path.join(npc_dir, x)) for x in os.listdir(npc_dir)):
                return True
        except Exception:
            pass
    db_path = os.path.join(target_dir, PROFILE.db_filename)
    if os.path.exists(db_path):
        try:
            conn = sqlite3.connect(db_path, timeout=2.0)
            cur = conn.cursor()
            for tbl in ("character_memory", "action_logs", "quest_logs", "character_personality", "custom_quests"):
                try:
                    row = cur.execute(f"SELECT count(*) FROM {tbl}").fetchone()
                    if row and row[0] > 0:
                        conn.close()
                        return True
                except sqlite3.Error:
                    pass
            conn.close()
        except Exception:
            pass
    return False

def _attested_parent_checkpoint(parent_world_id):
    """Accept the exact, explicitly frozen save produced by native save handling."""
    if not isinstance(parent_world_id, str) or not parent_world_id or sanitize_world_id(parent_world_id) != parent_world_id:
        return None
    checkpoint = get_world_dir(parent_world_id)
    try:
        with open(os.path.join(checkpoint, ".frozen"), "r", encoding="utf-8") as marker:
            if marker.read(32).strip() != "locked":
                return None
    except (OSError, UnicodeError):
        return None
    return checkpoint


def ensure_world_state_inherited(world_id, parent_world_id=None):
    """Initialize a mutable session only from its explicit frozen checkpoint, never a later sibling."""
    if not world_id:
        return
    target_dir = get_world_dir(world_id)
    if not ensure_world_dir(target_dir) or is_world_dir_populated(target_dir):
        return
    if not parent_world_id or parent_world_id == world_id:
        return
    source_dir = _attested_parent_checkpoint(parent_world_id)
    if not source_dir or not is_world_dir_populated(source_dir):
        print(f"[AI CORE HUB] Exact frozen checkpoint '{parent_world_id}' unavailable; no memory inheritance performed.")
        return
    print(f"[AI CORE HUB] Initializing active session '{world_id}' from exact frozen checkpoint '{parent_world_id}'")
    copy_memory_folder(source_dir, target_dir, target_world_id=world_id, skip_existing_canonical=True)

def copy_memory_folder(src_dir, dst_dir, target_world_id=None, skip_existing_canonical=False):
    """Copy a world folder (save, load, inherit), then mark the copy's permanent-memory lineage: it sees
    the source's lines written so far, without copying any of them."""
    src_world = os.path.basename(os.path.normpath(src_dir))
    dst_world = target_world_id or os.path.basename(os.path.normpath(dst_dir))
    heard_memory.flush()
    captured = heard_memory.capture_lineage(src_world)
    _copy_memory_folder_files(src_dir, dst_dir, target_world_id, skip_existing_canonical)
    heard_memory.on_world_copied(src_world, dst_world, captured=captured)
    _world_call("world bookmark", _world.world_copied, src_world, dst_world)  # world-engine


def _copy_memory_folder_files(src_dir, dst_dir, target_world_id=None, skip_existing_canonical=False):
    # The caller already flushed and captured the lineage before the copy.
    if not game_memory.ensure_world_dir(dst_dir):
        return
    for item in os.listdir(src_dir):
        if item.startswith("."):
            continue
        # NEVER copy SQLite WAL/SHM/journal sidecars directly: sqlite3.backup() already
        # captures all committed WAL pages cleanly, whereas copying raw sidecars over a
        # separately-checkpointed destination DB corrupts SQLite ('file is not a database').
        if item.lower().endswith(("-wal", "-shm", "-journal")):
            continue
        s = os.path.join(src_dir, item)
        d = os.path.join(dst_dir, item)
        if os.path.isfile(s):
            if item in (PROFILE.db_filename, "sentient_core.db"):
                if item == "sentient_core.db" and skip_existing_canonical and os.path.exists(d):
                    continue
                try:
                    src_conn = sqlite3.connect(s, timeout=15.0)
                    dst_conn = sqlite3.connect(d, timeout=15.0)
                    try:
                        src_conn.backup(dst_conn)
                    finally:
                        dst_conn.close()
                        src_conn.close()
                except Exception:
                    try:
                        shutil.copy2(s, d)
                    except Exception:
                        pass
                if item == PROFILE.db_filename and target_world_id:
                    game_memory.rekey_world_db(d, target_world_id)
            else:
                try:
                    shutil.copy2(s, d)
                except Exception:
                    pass
        elif os.path.isdir(s) and item in ["NPCs", "Quests"]:
            try:
                shutil.copytree(s, d, dirs_exist_ok=True)
            except Exception:
                pass

def _record_active_world_marker(world_id, parent_world_id=None):
    """Persist the live active mutable session ID so the Web Control Panel follows loads/saves immediately."""
    if not world_id:
        return
    try:
        wdir = get_world_dir(world_id)
        worlds_root = os.path.dirname(wdir)
        if not game_memory.ensure_world_dir(worlds_root):
            return
        marker_path = os.path.join(worlds_root, ".active_world.json")
        tmp_path = f"{marker_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        payload = {
            "world_id": str(world_id),
            "parent_world_id": str(parent_world_id or ""),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            with open(tmp_path, "w", encoding="utf-8") as mf:
                json.dump(payload, mf)
            for attempt in range(8):
                try:
                    os.replace(tmp_path, marker_path)
                    return
                except PermissionError:
                    if attempt == 7:
                        raise
                    time.sleep(0.025 * (attempt + 1))
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
    except Exception as exc:
        print(f"[AI CORE WARNING] Failed to write .active_world.json: {exc}")


def handle_save_game(frozen_save_id, prev_session_id, new_session_id):
    """
    1. Freeze current session into frozen_save_id, rekey its SQLite rows, and mark .frozen.
       Preserve `sentient_core.db` in frozen_save_id when already checkpointed by `compat.py`.
    2. Initialize mutable new_session_id from frozen_save_id (rekeyed) for continuing gameplay.
    """
    frozen_dir = get_world_dir(frozen_save_id)
    prev_dir   = get_world_dir(prev_session_id) if prev_session_id else None
    if new_session_id and new_session_id == frozen_save_id:
        new_session_id = f"{frozen_save_id}_session_{int(time.time())}"
    new_dir    = get_world_dir(new_session_id) if new_session_id else None

    if prev_dir and os.path.exists(prev_dir) and prev_dir != frozen_dir:
        print(f"[AI CORE HUB] Freezing save checkpoint '{frozen_save_id}' from active session '{prev_session_id}'")
        copy_memory_folder(prev_dir, frozen_dir, target_world_id=frozen_save_id, skip_existing_canonical=True)
        try:
            with open(os.path.join(frozen_dir, ".frozen"), "w") as f:
                f.write("locked")
        except Exception:
            pass
    elif os.path.exists(frozen_dir):
        game_memory.rekey_world_db(os.path.join(frozen_dir, PROFILE.db_filename), frozen_save_id)
        try:
            with open(os.path.join(frozen_dir, ".frozen"), "w") as f:
                f.write("locked")
        except Exception:
            pass
    
    if new_dir and new_dir != frozen_dir and os.path.exists(frozen_dir):
        print(f"[AI CORE HUB] Initializing post-save active session '{new_session_id}'")
        copy_memory_folder(frozen_dir, new_dir, target_world_id=new_session_id, skip_existing_canonical=False)
        _record_active_world_marker(new_session_id, frozen_save_id)

def _live_map_module():
    from sentient_core import live_map
    return live_map


def _live_map():
    """The process-wide live map (shared with the web panel); indexes the load order in the background."""
    root = os.getcwd()
    return _live_map_module().service(root, os.path.join(root, "Data", PROFILE.xse_folder, "Plugins", "Sentient", "map_cache"))


_LIVE_POSE = {"pose": None, "at": 0.0}  # the last player_pose from the plugin (live map)


def _apply_live_place(request_data):
    """Skyrim's wilderness cells have no names, so the plugin reports only the worldspace ("Skyrim"). Name the
    spot from the nearest map marker in the player's own load order ("Riverwood", "Skyrim, near Riverwood")."""
    try:
        pose = _LIVE_POSE.get("pose")
        if not isinstance(pose, dict) or pose.get("interior") or time.time() - float(_LIVE_POSE.get("at") or 0) > 15:
            return
        world = str(pose.get("world_name") or "").strip().lower()
        place = _live_map().place_name(pose)
        if not place:
            return
        player = request_data.get("player_data") if isinstance(request_data.get("player_data"), dict) else {}
        for holder, key in ((request_data, "active_cell"), (player, "cell")):
            cur = str(holder.get(key) or "").strip().lower()
            # The plugin may send a blank world name; then the bare worldspace text ("Skyrim") is what it sent.
            if (world and cur in (world, "the " + world)) or (not world and cur and "," not in cur and not str(pose.get("cell_name") or "").strip()):
                holder[key] = place
    except Exception as place_err:
        print(f"[AI CORE WARNING] Live map place name failed: {place_err}")


def update_environment_from_payload(world_id, request_data):
    if not world_id:
        return
    world_dir = get_world_dir(world_id)
    if os.path.exists(os.path.join(world_dir, ".frozen")):
        return
    parent_world_id = request_data.get("parent_world_id")
    ensure_world_state_inherited(world_id, parent_world_id)
    if not game_memory.ensure_world_dir(world_dir):
        return
    
    env_path = os.path.join(world_dir, "environment.json")

    # Load existing single-snapshot environment to avoid stripping rich data on partial updates
    existing_env = {}
    if os.path.exists(env_path):
        try:
            with open(env_path, 'r', encoding='utf-8') as evf:
                existing_env = json.load(evf)
        except Exception:
            pass
    existing_player = existing_env.get("player") if isinstance(existing_env.get("player"), dict) else {}

    incoming_player  = request_data.get("player_data")
    nearby_entities  = request_data.get("nearby_entities")
    incoming_target  = request_data.get("target_data")

    # 1. Merge player state into unified environment snapshot
    final_player = dict(existing_player)
    if isinstance(incoming_player, dict) and incoming_player:
        is_full_player_snapshot = ("health" in incoming_player and "skills" in incoming_player)
        for k, v in incoming_player.items():
            if is_full_player_snapshot and v is not None:
                # Full snapshot from game engine: allow empty lists (e.g. unequipped all gear)
                # and zero values (e.g. bounty cleared to 0) to overwrite stale cached values.
                final_player[k] = v
            elif v is not None and v != "" and v != {} and v != []:
                final_player[k] = v
            elif k not in final_player:
                final_player[k] = v

    # Sanitize engine-generated class identifier (e.g. "Generated:0xf2")
    p_class = str(final_player.get("class") or "").strip()
    if p_class.lower().startswith("generated:") or not p_class:
        final_player["class"] = "Adventurer"

    if final_player:
        factions = final_player.get("factions")
        if factions and isinstance(factions, list):
            db = open_db(world_id)
            if db:
                cursor = db.cursor()
                try:
                    for f in factions:
                        f_id = None
                        f_rank_label = "Member"
                        if isinstance(f, dict):
                            f_id = f.get("name") or f.get("id")
                            r_name = str(f.get("rank_name") or "").strip()
                            f_rank = f.get("rank", 0)
                            f_rank_label = r_name or f"Rank {f_rank}"
                        elif isinstance(f, str) and f.strip():
                            m_fac = re.match(r"^(.*?)\s*\((.*?)\)\s*$", f.strip())
                            if m_fac:
                                f_id, f_rank_label = m_fac.group(1).strip(), m_fac.group(2).strip()
                            else:
                                f_id = f.strip()
                        if f_id:
                            cursor.execute("""INSERT OR REPLACE INTO player_factions 
                                             (world_id, faction_name, rank_name, is_custom, status)
                                             VALUES (?, ?, ?, 0, 'joined')""",
                                           (world_id, str(f_id), str(f_rank_label)))
                    db.commit()
                except Exception as fe:
                    print(f"[AI CORE ERROR] Failed to update player factions: {fe}")
                db.close()

    # 2. Separate actors from non-actor environment objects
    actors_list = []
    env_objects_list = []
    has_explicit_nearby = isinstance(nearby_entities, list)
    if has_explicit_nearby:
        for ent in nearby_entities:
            if isinstance(ent, dict):
                e_type = ent.get("type", "")
                if "NPC" in e_type or "Creature" in e_type or ent.get("stats"):
                    actors_list.append(ent)
                else:
                    env_objects_list.append(ent)
    else:
        env_objects_list = existing_env.get("cell_objects", [])

    existing_target = existing_env.get("target") if isinstance(existing_env.get("target"), dict) else {}
    final_target = dict(existing_target)
    if isinstance(incoming_target, dict) and incoming_target:
        final_target = incoming_target

    # 3. Write single unified environment.json snapshot (eliminates legacy player_tracker/entity_tracker writes)
    active_cell = request_data.get("active_cell") or final_player.get("cell") or existing_env.get("active_cell") or "Unknown Cell"
    weather = request_data.get("weather") or final_player.get("weather") or existing_env.get("weather")
    game_time = request_data.get("game_time") or final_player.get("game_time") or existing_env.get("game_time")
    tracked_nearby = list(nearby_entities) if has_explicit_nearby else existing_env.get("nearby_entities", [])
    if not has_explicit_nearby and not tracked_nearby:
        tracked_nearby = list(actors_list) + list(env_objects_list)
    env_payload = {
        "active_cell": active_cell,
        "weather": weather,
        "game_time": game_time,
        "player": final_player,
        "target": final_target,
        "nearby_entities": tracked_nearby,
        "cell_objects": env_objects_list
    }
    try:
        serialized_env = format_compact_json(env_payload)
        with _ENV_JSON_WRITE_LOCK:
            tmp_env_path = f"{env_path}.{threading.get_ident()}.tmp"
            with open(tmp_env_path, 'w', encoding='utf-8') as evf:
                evf.write(serialized_env)
            for _attempt in range(8):
                try:
                    os.replace(tmp_env_path, env_path)
                    break
                except PermissionError:
                    if _attempt == 7:
                        with open(env_path, 'w', encoding='utf-8') as evf:
                            evf.write(serialized_env)
                        try:
                            os.remove(tmp_env_path)
                        except OSError:
                            pass
                    else:
                        time.sleep(0.015)
    except Exception as e:
        print(f"[AI CORE ERROR] Failed to write environment.json: {e}")

    # Record live LOS+detection sightings for 3-tier eavesdrop memory
    try:
        record_sightings_from_payload(world_id, request_data)
    except Exception as sight_err:
        print(f"[AI CORE WARNING] Failed to record player sightings: {sight_err}")

    # Scan and queue newly discovered nearby entities for batch personality pre-generation
    try:
        discovery_entities = list(nearby_entities) if isinstance(nearby_entities, list) else []
        if isinstance(incoming_target, dict) and incoming_target:
            discovery_entities.append(incoming_target)
        discover_and_queue_nearby_entities(world_id, discovery_entities, active_cell)
    except Exception as disc_err:
        print(f"[AI CORE ERROR] Failed to discover/queue nearby entities: {disc_err}")

def sanitize_world_id(raw_world_id):
    if not raw_world_id or not isinstance(raw_world_id, str):
        return "world_Traveler"
    w = raw_world_id.strip()
    if w in ["", "default", "world_", "world_unknown", "world_default"]:
        return "world_Traveler"
    if not w.startswith("world_"):
        w = "world_" + w
    w = re.sub(r'[^a-zA-Z0-9_]', '_', w)
    return w


_dialogue_interrupts = fieldcraft.DialogueTurns()


def _feature_turn(request, observation, npc_id, speaker, memory, text):
    m = _npc_mind.mind()
    target = observation.get("target") or {}
    raw_target = request.get("target_data") or {}
    social_id = fieldcraft.name_key(fieldcraft.actor_ref(raw_target) or request.get("instance_id") or npc_id)
    player = observation.get("player") or {}
    place = (observation.get("location") or {}).get("cell") or player.get("cell") or ""
    busy = any(row.get(key) for row in (request, raw_target, player) for key in ("in_combat", "hostile"))
    score = 50
    notes = []
    if m:
        _npc_mind.safe(m.observe_social, social_id, speaker.name, place, memory.get("short_term") or ())
        score = _npc_mind.safe(m.social_turn, social_id, text, target.get("disposition"), default=50)
        notes.extend(_npc_mind.safe(m.social_news, social_id, place, target.get("disposition"), default=[]))
    notes.append(fieldcraft.relationship_cue(score))
    companion = None
    truce_action = None
    cue = ""
    destination = fieldcraft.guide_destination(text)
    parley, toll = fieldcraft.truce_request(text)
    entry = fieldcraft.journal_note(text)
    if entry is not None:
        if m:
            _npc_mind.safe(m.journal_note, "Player note", speaker.name, place, entry)
        cue = "Briefly acknowledge that the player's note was written in the memory journal."
    elif destination is not None:
        cue = fieldcraft.local_guide(destination, observation) if not busy and score >= 40 else (
            "Decline to guide the player. Do not start a fight or take any other action."
        )
    elif parley:
        ref = fieldcraft.actor_ref(raw_target) or request.get("instance_id", "")
        cue = ("The player offered a toll. Decline the coin. Do not say safe passage was granted."
               if toll else "Acknowledge their attempt to negotiate without promising that guards, combat AI, or faction rules will change.")
        if (request.get("can_parley") is True and ref and fieldcraft.accepts_truce(text, score, False)
                and (toll is None or fieldcraft.commits_toll(text))):
            truce_action = {"action": "negotiated_truce", "ref": ref, "value": toll or 0}
            cue = "Tell the player to stand down. Do not say the fight is already over or that money has changed hands."
        elif toll and request.get("can_parley") is True and not fieldcraft.commits_toll(text):
            cue = "No payment has changed hands. Ask the player to say they will pay if they mean to commit."
        elif not busy and toll is None and score >= 55:
            cue = "The player is asking to pass. Make room socially if your role permits it. Make no promises about locks, guards, or legal access."
    elif fieldcraft.invitation(text):
        if not busy:
            companion = fieldcraft.invited_actor(text, request, fieldcraft.actor_ref(raw_target) or request.get("instance_id", ""), speaker.name)
        cue = ("The invited person can hear you. Give a short acknowledgment and leave the next line for them."
               if companion else "The invited person is unavailable or ambiguous. Say so briefly without speaking for them.")
    if cue:
        notes.append(cue + " Speak only, without action or inventory tags.")
    return notes, cue, companion, place, truce_action


def _companion_comment(api_key, model_name, world_id, request, companion, speaker, topic, reply, stop):
    name = str(companion.get("name") or "").strip()
    ref = fieldcraft.actor_ref(companion)
    base = str(companion.get("id") or companion.get("npc_id") or "")
    kind = str(companion.get("type") or companion.get("entity_type") or "NPC")
    if not gameplay.creature_can_talk(entity_type=kind, record_id=base, name=name):
        return None
    canon = prompt_generator.get_canonical_npc_lore(base.split("#", 1)[0], name) or {}
    stats = companion.get("stats") or {}
    role = companion.get("class") or stats.get("class") or canon.get("class") or "traveler"
    canon_text = canon.get("home_details") or canon.get("description") or ""
    recent = load_memory(world_id, f"{base}#{ref}").get("permanent_entries") or []
    system = (
        f"You are {name}, a {role}, a living participant nearby in this game's world. {str(canon_text)[:300]} "
        f"Your own established memories: {json.dumps(recent[-3:], ensure_ascii=False)[:420]}. "
        "The player invited you to weigh in. Reply in one brief spoken sentence in your own voice. "
        "Do not impersonate anyone else, claim to know private matters, or use inventory or action tags."
    )
    question = f"Player: {topic}\n{speaker.name}: {reply}"
    spoken = call_gemini_api(api_key, model_name, system, [{"role": "user", "text": question}],
                             max_tokens=75, should_stop=stop)
    if stop() or not spoken:
        return None
    spoken, _ = parse_engine_action_tags(spoken)
    spoken = re.sub(r"\[[^\]]*\]", "", spoken)
    spoken = clean_dialogue_text(spoken.splitlines()[0] if spoken.splitlines() else "", name, world_id)
    spoken = lore_check.validate(spoken, name, world_id, request)
    if not spoken:
        return None
    item = {"speaker": name, "speaker_id": ref, "text": spoken[:300], "invited_companion": True}
    if sentient_voice.VOICE_CONFIG.get("tts_enabled", False) and request.get("voice_enabled", True):
        try:
            audio = sentient_voice.generate_npc_speech(
                item["text"], npc_name=name, race=companion.get("race") or stats.get("race") or canon.get("race") or "",
                gender=companion.get("gender") or stats.get("gender") or canon.get("gender") or "m",
                npc_id=base.split("#", 1)[0], voice_type=companion.get("voice_type") or None,
                req_id=f"{request.get('request_id', 'request')}_companion",
            )
            if audio:
                item["audio_file"] = audio
                item["audio_duration"] = sentient_voice.get_audio_duration_seconds(audio)
        except Exception as exc:
            print(f"[AI VOICE WARNING] Companion voice: {exc}")
    return item


def process_request(api_key, model_name, payload):
    if isinstance(payload, dict):
        payload = json.dumps(payload, ensure_ascii=False)
    is_interactive = False
    is_vision_chat = False
    req_obj = None
    try:
        req_obj = json.loads(payload) if isinstance(payload, str) else payload
        cmd = req_obj.get("command") if isinstance(req_obj, dict) else None
        is_vision_chat = str(cmd or "").lower() in {"dialogue", "listen_to_conversation", "player_speak", "player_thoughts"}
        if cmd in ["sync_environment", "record_event", "record_dialogue", "load_game", "quickload", "save_game", "save_checkpoint", "quicksave", "fork", "background_vision", "vision_observation", "ambient_bark", "ping", "test", "shutdown", "cancel_microphone_listen", "play_host_audio"]:
            is_interactive = False
        else:
            is_interactive = True
    except Exception:
        is_interactive = False

    # game_ipc records the canonical contract immediately before invoking this
    # handler. Attach it to the request so environment tracking and prompt
    # construction consume the same normalized observation instead of a second
    # lossy parse of engine-specific fields.
    if isinstance(req_obj, dict):
        for key in ("request_id", "requestId", "event_id", "eventId", "id"):
            request_id = req_obj.get(key)
            if request_id:
                canonical_context = game_ipc.consume_canonical_context(str(request_id))
                if canonical_context:
                    req_obj = dict(req_obj)
                    req_obj["_canonical_context"] = canonical_context
                    payload = json.dumps(req_obj, ensure_ascii=False)
                break

    if is_vision_chat and isinstance(req_obj, dict):
        # Make the no-vision-during-chat rule explicit at the final handler
        # boundary as well as inside the canonical adapter.
        req_obj = dict(req_obj)
        for key in ("image", "images", "screenshot", "screenshots", "vision", "vision_frame"):
            req_obj.pop(key, None)
        payload = json.dumps(req_obj, ensure_ascii=False)

    interrupt = None
    if isinstance(req_obj, dict) and req_obj.get("command") in {"dialogue", "load_game", "quickload", "fork"}:
        interrupt = _dialogue_interrupts.begin(sanitize_world_id(req_obj.get("world_id", "default")))
    if is_vision_chat:
        _vision_gate.begin_chat()
    if is_interactive:
        begin_interactive_request()

    t_request = time.perf_counter()
    try:
        response = _process_request_impl(api_key, model_name, payload)
        _log_core_shadow(req_obj, response)
        took = time.perf_counter() - t_request
        if took > 2.0:
            print(f"[SLOW REQUEST] {(req_obj or {}).get('command') if isinstance(req_obj, dict) else '?'} took {took:.1f}s")
        return response
    except StreamStopped:
        return json.dumps({"done": True, "status": "skipped", "reason": "interrupted"})
    except Exception as e:
        print(f"[AI CORE ERROR] Exception in process_request: {e}")
        import traceback
        traceback.print_exc()
        return json.dumps({"reply": "*(An error occurred in the AI daemon. Please send daemon_debug.log to the developer for examination.)*"})
    finally:
        _dialogue_interrupts.finish(interrupt)
        if is_vision_chat:
            _vision_gate.end_chat()
        if is_interactive:
            end_interactive_request()

def _process_request_impl(api_key, model_name, payload):
    request_data = extract_json_from_text(payload)
    if not isinstance(request_data, dict):
        preview = str(payload or "")[:500].replace("\n", "\\n")
        print("[AI CORE ERROR] Invalid JSON payload received.")
        print(f"[AI CORE ERROR] Raw payload preview: {preview}")
        return json.dumps({"reply": "*(Arcane static rings in your ears. The message was garbled.)*"})
        
    command = request_data.get("command")
    if command == "hud_display_ack":
        return json.dumps({"status":"ok" if _le_accept_hud_receipt(request_data) else "error","done":True})
    if command == "shutdown":
        print("[AI CORE HUB] Received remote shutdown request. Exiting...")
        global should_shutdown
        should_shutdown = True
        return json.dumps({"status": "shutdown_ok"})

    if command == "player_pose":  # live map: where the player stands, once a second (fire-and-forget)
        _world.note_interior(request_data)
        if isinstance(request_data.get("pose"), dict):
            _LIVE_POSE.update(pose=dict(request_data["pose"]), at=time.time())
        if not _POSE_BUSY.acquire(blocking=False):
            return json.dumps({"status": "ok", "skipped": "busy"})
        try:
            from pathlib import Path as _Path
            _pw_id = sanitize_world_id(request_data.get("world_id", "default"))
            _pose_root = _Path(os.path.dirname(get_world_dir(_pw_id)))
            os.makedirs(_pose_root, exist_ok=True)
            _mem_free = memory_write_lock.acquire(blocking=False)
            if _mem_free:
                memory_write_lock.release()
                _named_actors = _name_pose_actors(_pw_id, request_data.get("actors"))
            else:
                _named_actors = request_data.get("actors") or []
            _live_map_module().write_pose(_pose_root / ".live_pose.json", request_data.get("pose"),
                                          _named_actors,
                                          request_data.get("scene_phase"))
            if isinstance(request_data.get("pose"), dict):
                _LIVE_POSE.update(pose=dict(request_data["pose"]), at=time.time())
                _live_map().note_pose(request_data["pose"], _live_map_module().character_key(request_data.get("world_id")),
                                      _pose_root / ".map_seen.json")
        except Exception as pose_err:
            print(f"[AI CORE WARNING] Live map pose not stored: {pose_err}")
        finally:
            _POSE_BUSY.release()
        return json.dumps({"status": "ok"})

    _apply_live_place(request_data)
        
    world_id = sanitize_world_id(request_data.get("world_id", "default"))
    parent_world_id = request_data.get("parent_world_id")
    if command not in {"save_game", "save_checkpoint", "quicksave", "fork"} and parent_world_id and not _attested_parent_checkpoint(parent_world_id):
        request_data = dict(request_data)
        request_data.pop("parent_world_id", None)
        parent_world_id = None
    if world_id not in _WORLDS_SET_UP:
        with _WORLD_SETUP_LOCK:  # one copy of the save into a new session, never two at once
            ensure_world_state_inherited(world_id, parent_world_id)
            if parent_world_id or is_world_dir_populated(get_world_dir(world_id)):
                _WORLDS_SET_UP.add(world_id)
            _POSE_NAMES_OK.add(world_id)
    _npc_mind_world(command, world_id, parent_world_id, request_data)  # npc-engine: per-save NPC state
    request_data["_scene_interior"] = _world.interior_for(request_data)
    _world_call("world observe", _world.observe_request, world_id, parent_world_id, request_data)  # world-engine
    custom_sys_prompt = request_data.get("system_prompt", "")
    
    if command == "ping" or command == "test":
        print("[AI CORE HUB] Received ping/test request from client successfully!")
        return json.dumps({"status": "ok", "reply": "Connection test successful! Backend is fully operational."})

    if command == "cancel_microphone_listen":
        try:
            sentient_voice.cancel_microphone_listen()
        except Exception:
            pass
        return json.dumps({"status": "cancelled"}, ensure_ascii=False)

    if command == "play_host_audio":
        audio_rel = str(request_data.get("audio_file") or "").strip()
        ok_play = sentient_voice.play_host_audio_async(audio_rel)
        return json.dumps({"status": "ok" if ok_play else "skipped"}, ensure_ascii=False)

    if command == "listen_for_speech":
        try:
            console.feed("Listening...", "quiet", log=True)
            audio_path = sentient_voice.listen_for_speech_auto_vad(
                str(request_data.get("request_id") or "vad"),
                max_wait_for_speech_seconds=float(request_data.get("timeout") or 12.0),
                on_speech_start=lambda: (
                    game_ipc.emit_stream_event({"speech_started": True}),
                    game_ipc.emit_stream_event({"progress": "Speech detected; listening..."}),
                ),
            )
            if not audio_path:
                print("[AI VOICE] listen_for_speech: no_speech (no wav / timeout / cancelled)")
                return json.dumps({"status": "no_speech", "transcript": "", "audio_bytes": 0}, ensure_ascii=False)
            audio_bytes = 0
            try:
                audio_bytes = int(os.path.getsize(audio_path))
            except OSError:
                audio_bytes = -1
            game_ipc.emit_stream_event({"progress": "Transcribing speech..."})
            transcript = sentient_voice.transcribe_audio(audio_path)
            print(f"[AI VOICE] listen_for_speech: audio_bytes={audio_bytes} transcript_len={len(transcript or '')}")
            p_name_sub = str(request_data.get("player_name") or "").strip()
            if not p_name_sub:
                p_name_sub = load_player_status_from_env_json(world_id)[0]
            if not p_name_sub or p_name_sub == "the player":
                p_name_sub = "Player"
            return json.dumps({
                "status": "ok",
                "transcript": transcript,
                "audio_bytes": audio_bytes,
                "audio_file": audio_path,
                "subtitle": {"speaker": p_name_sub, "text": transcript},
            }, ensure_ascii=False)
        except Exception as voice_error:
            err_str = str(voice_error)
            if "empty transcript" in err_str.lower():
                print(f"[AI VOICE] listen_for_speech: empty transcript ({err_str})")
                return json.dumps({"status": "no_speech", "transcript": "", "audio_bytes": -1, "error": err_str}, ensure_ascii=False)
            print(f"[AI VOICE ERROR] Hands-free VAD listen failed: {voice_error}")
            return json.dumps({
                "status": "error",
                "error": err_str,
                "reply": "Voice input unavailable.",
            }, ensure_ascii=False)

    if command == "record_microphone_start":
        try:
            recording_path = sentient_voice.start_microphone_recording(str(request_data.get("request_id") or "toggle"))
            console.feed("Listening...", "quiet", log=False)
            return json.dumps({"status": "recording", "audio_path": recording_path}, ensure_ascii=False)
        except Exception as voice_error:
            print(f"[AI VOICE ERROR] Toggle-to-talk start failed: {voice_error}")
            return json.dumps({
                "status": "error",
                "error": str(voice_error),
                "reply": "Microphone unavailable; no fallback capture service is configured.",
            }, ensure_ascii=False)

    if command == "record_microphone_stop":
        try:
            audio_path = sentient_voice.stop_microphone_recording()
            transcript = sentient_voice.transcribe_audio(audio_path)
            p_name_sub = str(request_data.get("player_name") or "").strip()
            if not p_name_sub:
                p_name_sub = load_player_status_from_env_json(world_id)[0]
            if not p_name_sub or p_name_sub == "the player":
                p_name_sub = "Player"
            return json.dumps({
                "status": "ok",
                "transcript": transcript,
                "subtitle": {"speaker": p_name_sub, "text": transcript},
            }, ensure_ascii=False)
        except Exception as voice_error:
            print(f"[AI VOICE ERROR] Toggle-to-talk stop/transcription failed: {voice_error}")
            return json.dumps({
                "status": "error",
                "error": str(voice_error),
                "reply": "Voice input unavailable; no fallback speech service is configured.",
            }, ensure_ascii=False)

    if command == "transcribe_audio":
        try:
            transcript = sentient_voice.transcribe_audio(str(request_data.get("audio_path") or ""))
            p_name_sub = str(request_data.get("player_name") or "").strip()
            if not p_name_sub:
                p_name_sub = load_player_status_from_env_json(world_id)[0]
            if not p_name_sub or p_name_sub == "the player":
                p_name_sub = "Player"
            return json.dumps({
                "status": "ok",
                "transcript": transcript,
                "subtitle": {"speaker": p_name_sub, "text": transcript},
            }, ensure_ascii=False)
        except Exception as voice_error:
            print(f"[AI VOICE ERROR] Toggle-to-talk transcription failed: {voice_error}")
            return json.dumps({
                "status": "error",
                "error": str(voice_error),
                "reply": "Voice input unavailable; no fallback speech service is configured.",
            }, ensure_ascii=False)

    if command in {"background_vision", "vision_observation"}:
        context = request_data.get("_canonical_context") or {}
        if context.get("vision_blocked"):
            return json.dumps({
                "status": "paused",
                "reply": "Background vision paused while an active conversation is running.",
            }, ensure_ascii=False)
        observation_id = str(request_data.get("request_id") or request_data.get("event_id") or f"vision_{int(time.time() * 1000)}")
        observation = BackgroundVisionObservation(
            observation_id=observation_id,
            captured_at=str(request_data.get("captured_at") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
            cell=str(request_data.get("active_cell") or request_data.get("cell") or "unknown cell"),
            summary=str(request_data.get("summary") or request_data.get("description") or ""),
            entities=tuple(str(item) for item in (request_data.get("entities") or []) if str(item).strip()),
            confidence=float(request_data.get("confidence") or 0.0),
        )
        if not _vision_gate.complete_background_probe(observation):
            return json.dumps({"status": "paused", "reply": "Background vision is paused during dialogue."}, ensure_ascii=False)
        vision_path = os.path.join(get_world_dir(world_id), "background_vision.json")
        try:
            os.makedirs(os.path.dirname(vision_path), exist_ok=True)
            with open(vision_path, "w", encoding="utf-8") as vf:
                json.dump(observation.to_context(), vf, ensure_ascii=False, indent=2)
        except Exception as vision_error:
            return json.dumps({"status": "error", "error": str(vision_error)}, ensure_ascii=False)
        return json.dumps({"status": "ok", "vision": observation.to_context()}, ensure_ascii=False)
    
    if command in ["load_game", "quickload", "sync_environment"]:
        if command in ["load_game", "quickload"]:
            # Vision Â§10: invalidate stale conversation caches & discard abandoned background pregen jobs on load
            _conversations.clear()
            clear_lessons()
            with _ambient_bark_lock:
                _ambient_bark_last.clear()
            clear_recent_player_sightings(world_id)
            dm_director.reset_listen_scene_history(world_id)
            if parent_world_id:
                clear_recent_player_sightings(parent_world_id)
                dm_director.reset_listen_scene_history(parent_world_id)
            with PREGEN_LOCK:
                PENDING_PREGEN_QUEUE[:] = [c for c in PENDING_PREGEN_QUEUE if c.get("world_id") == world_id]
        check_and_import_game_database(world_id)
        check_and_import_custom_lore(world_id)
        update_environment_from_payload(world_id, request_data)
        game_memory.export_active_actor_names(world_id)
        _record_active_world_marker(world_id, parent_world_id)
        if command != "sync_environment":
            print(f"[AI CORE HUB] Activated active playing session '{world_id}' (Parent Save: '{parent_world_id}')")
            player = request_data.get("player_data") or {}
            where = f" in {player['cell']}" if player.get("cell") else ""
            console.feed(f"Game loaded: {player.get('name') or 'your character'}{where}.", log=False)
        return json.dumps({"status": "ok"})

    if command in ["save_game", "save_checkpoint", "quicksave"]:
        frozen_save_id  = world_id
        prev_session_id = sanitize_world_id(request_data.get("parent_world_id")) if request_data.get("parent_world_id") else None
        raw_new_sess    = request_data.get("new_session_id")
        new_session_id  = sanitize_world_id(raw_new_sess) if raw_new_sess else None
        # Update live session environment BEFORE freezing so the checkpoint captures up-to-the-second state
        if prev_session_id and prev_session_id != frozen_save_id:
            update_environment_from_payload(prev_session_id, request_data)
        handle_save_game(frozen_save_id, prev_session_id, new_session_id)
        if new_session_id and new_session_id != frozen_save_id:
            check_and_import_game_database(new_session_id)
            check_and_import_custom_lore(new_session_id)
            update_environment_from_payload(new_session_id, request_data)
            game_memory.export_active_actor_names(new_session_id)
            _record_active_world_marker(new_session_id, frozen_save_id)
        console.feed("Game saved; memories saved with it.", "quiet", log=False)
        return json.dumps({"status": "ok"})

    if command == "fork":
        old_world_id = sanitize_world_id(request_data.get("old_world_id", "default"))
        new_world_id = sanitize_world_id(request_data.get("new_world_id"))
        _conversations.clear()
        clear_lessons()
        with _ambient_bark_lock:
            _ambient_bark_last.clear()
        clear_recent_player_sightings(old_world_id)
        clear_recent_player_sightings(new_world_id)
        dm_director.reset_listen_scene_history(old_world_id)
        dm_director.reset_listen_scene_history(new_world_id)
        with PREGEN_LOCK:
            PENDING_PREGEN_QUEUE[:] = [c for c in PENDING_PREGEN_QUEUE if c.get("world_id") == new_world_id]
        fork_world_memories(old_world_id, new_world_id)
        game_memory.export_active_actor_names(new_world_id)
        _record_active_world_marker(new_world_id, old_world_id)
        return json.dumps({"status": "ok"})
        
    check_and_import_game_database(world_id)
    check_and_import_custom_lore(world_id)
    
    if command == "record_event":
        event_text = request_data.get("event")
        _world_call("world event", _world.event_text, world_id, event_text, request_data)  # world-engine
        update_environment_from_payload(world_id, request_data)

        action_log = load_action_log(world_id)
        if event_text:
            action_log["short_term"].append(event_text)
            mind = _npc_mind.mind()
            if mind and isinstance(event_text, str) and (" was killed by " in event_text or " was arrested " in event_text):
                scene = _dialogue_observation(request_data)
                place = (scene.get("location") or {}).get("cell") or (scene.get("player") or {}).get("cell") or ""
                # Associate the public event with a living nearby witness reported by the engine.
                witnesses = [
                    row for row in scene.get("nearby_entities") or ()
                    if row.get("kind") == "npc" and row.get("alive") is not False
                    and fieldcraft.distance_to_player(row) <= 350 and row.get("name")
                    and (row.get("line_of_sight") or {}).get("visible") is not False
                    and row["name"].casefold() not in event_text.casefold()
                ]
                if place and witnesses:
                    witness = min(witnesses, key=fieldcraft.distance_to_player)
                    ref = fieldcraft.actor_ref(witness.get("source_payload") or {}) or witness.get("id")
                    _npc_mind.safe(mind.observe_social, fieldcraft.name_key(ref), witness["name"], place, (), [(event_text, place)])
            if isinstance(event_text, str) and event_text.startswith("Quest Journal Updated:"):
                journal_body = event_text[len("Quest Journal Updated:"):].strip()
                if journal_body:
                    if mind:
                        _npc_mind.safe(mind.journal_note, "Quest", "", request_data.get("active_cell") or "", journal_body)
                    quest_log = load_quest_log(world_id)
                    j_entry = f"Journal: {journal_body}"
                    if j_entry not in quest_log.get("short_term", []):
                        quest_log.setdefault("short_term", []).append(j_entry)
                        save_quest_log(world_id, quest_log)
                        print(f"[AI CORE JOURNAL] Recorded engine journal entry: {journal_body[:120]}")
            elif isinstance(event_text, str) and (" was killed by " in event_text or " drowned in " in event_text):
                dm_director.record_world_chronicle(world_id, event_text, scope="local")
                if " was killed by " in event_text:
                    dm_director.update_player_legend(world_id, deed=event_text)
        
        def _bg_event_compress():
            try:
                handle_action_compression(api_key, model_name, world_id, action_log, custom_sys_prompt)
                save_action_log(world_id, action_log)
            except Exception as e_act:
                print(f"[AI CORE ERROR] Background action compression error: {e_act}")
                
        bg_executor.submit(_bg_event_compress)
        return json.dumps({"status": "ok"})
        
    if command == "record_dialogue":
        npc_id = request_data.get("npc_id")
        npc_name = request_data.get("npc", "NPC")
        prompt_text = request_data.get("prompt")
        reply_text = request_data.get("reply")
        
        if not npc_id:
            print("[AI CORE ERROR] record_dialogue missing npc_id!")
            raise ValueError("npc_id is required for record_dialogue")
            
        try:
            update_environment_from_payload(world_id, request_data)
            cleaned_prompt = clean_dialogue_text(prompt_text, npc_name, world_id)
            cleaned_reply = clean_dialogue_text(reply_text, npc_name, world_id)
            
            npc_mem = load_memory(world_id, npc_id)
            if cleaned_prompt:
                npc_mem["short_term"].append({"role": "user", "text": cleaned_prompt})
            if cleaned_reply:
                npc_mem["short_term"].append({"role": "model", "text": cleaned_reply})
            handle_compression(api_key, model_name, world_id, npc_name, npc_mem, False)
            save_memory(world_id, npc_id, npc_mem)

            # Keep vanilla/ambient speech in the active overhearing session as well
            # as the speaker's private memory.  This lets the next AI-directed scene
            # react to what guards and townspeople actually said moments ago.
            if cleaned_reply:
                active_cell = request_data.get("active_cell") or "the area"
                observed = f"[Vanilla dialogue overheard in {active_cell}] {npc_name}: \"{cleaned_reply}\""
                listen_mem = load_memory(world_id, "Listen_Session")
                recent_listen = [m.get("text", "") for m in listen_mem.get("short_term", [])[-8:] if isinstance(m, dict)]
                if observed not in recent_listen:
                    listen_mem["short_term"].append({"role": "user", "text": observed})
                    if len(listen_mem["short_term"]) > 30:
                        listen_mem["short_term"] = listen_mem["short_term"][-25:]
                    save_memory(world_id, "Listen_Session", listen_mem)
                nearby_entities = request_data.get("nearby_entities") or []
                distribute_proximity_overhearing(
                    world_id,
                    nearby_entities,
                    {npc_id, request_data.get("instance_id"), npc_name},
                    observed,
                    max_dist=1200.0,
                    event_desc=f"vanilla dialogue by {npc_name} in {active_cell}",
                )
            
            # Record this vanilla conversation in the global Action Log if not already present
            if cleaned_prompt and cleaned_reply:
                action_log = load_action_log(world_id)
                recent_entries = action_log.get("short_term", [])[-5:]
                if not any(cleaned_reply in existing_entry for existing_entry in recent_entries):
                    p_name, _, _, _, _ = load_player_status_from_env_json(world_id)
                    action_text = f"{p_name} spoke with {npc_name} about '{cleaned_prompt}', who responded: \"{cleaned_reply}\""
                    action_log["short_term"].append(action_text)
                    handle_action_compression(api_key, model_name, world_id, action_log, custom_sys_prompt)
                    save_action_log(world_id, action_log)
        except Exception as e:
            print(f"[AI CORE ERROR] Failed to record dialogue to SQLite/Log: {e}")
            import traceback
            traceback.print_exc()
            raise e
            
        return json.dumps({"status": "ok"})
        
    update_environment_from_payload(world_id, request_data)

    if command == "listen_to_conversation":
        return handle_listen_to_conversation(api_key, model_name, world_id, request_data)

    if command == "radiant_conversation":
        return handle_listen_to_conversation(api_key, model_name, world_id, request_data, is_radiant=True)

    if command == "ambient_bark":
        return handle_ambient_bark(api_key, model_name, world_id, request_data)

    if request_data.get("mode") in ["player_speak", "player_thoughts"] or command in ["player_speak", "player_thoughts"]:
        return handle_player_speak(api_key, model_name, world_id, request_data, custom_sys_prompt)
        
    prompt = request_data.get("prompt", "")
    raw_npc_name = request_data.get("npc", "Narrator")
    raw_npc_id = request_data.get("npc_id", "Narrator")
    entity_type = request_data.get("entity_type", "NPC")
    is_narrator = (raw_npc_id or "").strip().lower() == "narrator"

    target_data_init = request_data.get("target_data") if isinstance(request_data.get("target_data"), dict) else {}
    target_instance_id = str(request_data.get("instance_id") or target_data_init.get("instance_id") or "").strip()
    if is_narrator:
        npc_id, npc_name = raw_npc_id, raw_npc_name
    else:
        npc_id, npc_name = _resolve_actor_identity(
            world_id,
            raw_npc_id,
            raw_npc_name,
            race=str(target_data_init.get("race") or ""),
            gender=str(target_data_init.get("gender") or ""),
            role=str(target_data_init.get("class") or entity_type or "citizen"),
            entity_type=entity_type,
            instance_id=target_instance_id,
        )
        # Direct 1-on-1 conversation counts as a recent player sighting in this cell
        if request_data.get("los_to_player") is not False and request_data.get("detected_player") is not False:
            p_data_sig = request_data.get("player_data") if isinstance(request_data.get("player_data"), dict) else {}
            sig_cell = str(request_data.get("active_cell") or p_data_sig.get("cell") or target_data_init.get("cell") or "").strip()
            record_player_sighting(
                world_id,
                npc_id,
                sig_cell,
                player_name=str(p_data_sig.get("name") or ""),
                player_race=str(p_data_sig.get("race") or ""),
                npc_name=npc_name,
            )
    
    npc_mem = load_memory(world_id, npc_id)
    narrator_mem = load_memory(world_id, "Narrator")
    action_log = load_action_log(world_id)
    quest_log = load_quest_log(world_id)
    player_text = None
    if not is_narrator:
        if prompt.startswith("Speak a short"):
            p_data_raw = request_data.get("player_data") or {}
            p_name = p_data_raw.get("name") or "You"
            p_race = _race_or_missing(p_data_raw.get("race"), "p_data_raw line6458")
            p_gender = _field_or_missing(p_data_raw.get("gender"), "gender", "p_data_raw line6469")
            p_class = p_data_raw.get("class") or "Adventurer"
            active_cell = p_data_raw.get("cell") or request_data.get("active_cell") or PROFILE.default_region

            target_data_raw = request_data.get("target_data") or {}
            t_race = target_data_raw.get("race") or ""
            t_class = target_data_raw.get("class") or ""
            target_desc = f"{t_race} {t_class}".strip() or "local"

            # 1. Immediate visible surroundings (items, containers, doors, nearby actors)
            nearby_list = request_data.get("nearby_entities") or []
            surroundings_items = []
            for ent in nearby_list[:25]:
                ent_name = ent.get("name") or ent.get("id") or ""
                ent_type = ent.get("type") or ""
                ent_dist = ent.get("distance", 999)
                if not ent_name or ent_name.lower() in [p_name.lower(), npc_name.lower(), "player"]:
                    continue
                if any(k in ent_type for k in ["NPC", "Creature", "Container", "Door", "Item", "Weapon", "Armor", "Static"]):
                    surroundings_items.append(f"{ent_name} ({ent_type}, ~{ent_dist} units)")
            surroundings_str = "; ".join(surroundings_items[:8]) if surroundings_items else "Open, quiet surroundings"

            # 2. Extract recent conversation context between player and this NPC
            recent_turns = []
            for m in npc_mem.get("short_term", [])[-6:]:
                role = m.get("role", "")
                text = (m.get("text") or "").strip()
                if not text or text.startswith("Speak a short") or text.startswith("Deliver an in-character"):
                    continue
                text = re.sub(r'\[SYSTEM INSTRUCTION:[^\]]+\]', '', text).strip()
                speaker = p_name if role == "user" else npc_name
                recent_turns.append(f"{speaker}: \"{text}\"")
            dialogue_history_str = "\n".join(recent_turns) if recent_turns else "None (just initiated dialogue)."

            # 3. Last thing NPC said
            last_npc_said = None
            for m in reversed(npc_mem.get("short_term", [])):
                if m.get("role") == "model":
                    last_npc_said = (m.get("text") or "").strip()
                    break

            last_npc_cue = f'\n- {npc_name} just said to you: "{last_npc_said}". Respond naturally to this!' if last_npc_said else f"\n- Initiate the discussion with {npc_name} naturally based on your location and situation."

            player_gen_prompt = f"""You are {p_name} ({p_race} {p_gender} {p_class}), {LORE.PLAYER_ROLE}.
Current Location: {active_cell}
Speaking Directly To: {npc_name} ({target_desc})
Immediate Surroundings: {surroundings_str}

### Recent Conversation with {npc_name}:
{dialogue_history_str}
{last_npc_cue}

### DIRECTIVES:
- Speak 1 short, natural, in-character sentence directly to {npc_name}.
- React directly to what was just said or reference your immediate surroundings in {active_cell}.
- DO NOT repeat phrases, questions, or greetings you or {npc_name} already said earlier.
- DO NOT output internal thoughts, internal monologue, or thinking tags!
- DO NOT output quotes, asterisks, sound effects, or speaker labels. Output ONLY the raw spoken words."""

            player_spoken_reply = call_gemini_api(api_key, model_name, player_gen_prompt, [], max_tokens=75)
            player_spoken_reply = clean_player_speech_text(clean_utf8_to_ansi(player_spoken_reply))
            if not player_spoken_reply:
                return json.dumps({"done": True, "status": "error", "error": "local model returned empty generated player speech"})
            player_text = player_spoken_reply
            prompt = player_text

        effective_prompt = prompt
        prompt_lower = prompt.strip().lower()
        short_mem = npc_mem.get("short_term", [])
        
        p_name, _, _, _, _ = load_player_status_from_env_json(world_id)
        if "handed over " in prompt_lower:
            item_details = prompt.replace("The player handed over ", "").replace(" to you.", "").strip()
            effective_prompt = f"{prompt} [SYSTEM INSTRUCTION: The player just handed over {item_details}. React naturally in character based on your personality and current disposition (at 50+ be warm and appreciative; otherwise guarded or casual)â€”acknowledge what was given organically without over-apologizing or fawning.]"
            action_log["short_term"].append(f"{p_name} handed over {item_details} to {npc_name}.")
            save_action_log(world_id, action_log)
        elif "refused to give" in prompt_lower or "refused the request" in prompt_lower:
            item_details = prompt.replace("The player refused to give you ", "").replace(".", "").strip()
            effective_prompt = f"{prompt} [SYSTEM INSTRUCTION: The player just refused to give you {item_details}! Express disappointment, frustration, or sadness in alignment with your personality, reacting directly to their refusal in your spoken dialogue.]"
            action_log["short_term"].append(f"{p_name} refused to give {item_details} to {npc_name}.")
            save_action_log(world_id, action_log)
        elif "accepted " in prompt_lower:
            item_details = prompt.replace("The player accepted ", "").replace(" from you.", "").strip()
            effective_prompt = f"{prompt} [SYSTEM INSTRUCTION: The player ALREADY accepted and received {item_details}! You MUST NOT append any '[GIVE_ITEM: ...]' tag again! Simply express pleasure, warmth, or satisfaction in spoken dialogue without attaching any item tags!]"
            action_log["short_term"].append(f"{npc_name} gave {item_details} to {p_name}.")
            save_action_log(world_id, action_log)
        elif "declined " in prompt_lower:
            item_details = prompt.replace("The player declined ", "").replace(" offered by you.", "").strip()
            effective_prompt = f"{prompt} [SYSTEM INSTRUCTION: The player just declined {item_details}! Express surprise, polite acceptance, or mild disappointment in your spoken dialogue without attaching any item tags.]"
            action_log["short_term"].append(f"{p_name} declined {item_details} offered by {npc_name}.")
            save_action_log(world_id, action_log)
        elif prompt_lower in ["greet the player.", "greet the player"]:
            def is_valid_player_chat(m):
                if m.get("role") != "user":
                    return False
                t = (m.get("text") or "").strip()
                t_lower = t.lower()
                if not t:
                    return False
                if t_lower in ["voice", "greeting", "dialogue", "greet the player.", "greet the player"]:
                    return False
                if t.startswith("[Overheard") or t.startswith("Overheard"):
                    return False
                if t.startswith("Speak a short") or t.startswith("Describe what you observe"):
                    return False
                return True

            real_user_msgs = [m for m in short_mem if is_valid_player_chat(m)]
            if len(real_user_msgs) > 0:
                last_user_msg = real_user_msgs[-1].get("text", "").lower()
                if any(w in last_user_msg for w in ["goodbye", "farewell", "bye", "see you", "leaving"]):
                    effective_prompt = "The player previously said goodbye and has now returned shortly after to speak with you again. Deliver a natural re-engagement greeting acknowledging seeing them again so soon (e.g. 'Back so soon?', 'Did you forget to ask me something, sera?', 'Ah, you're backâ€”what else is on your mind?'). Do NOT give a cold, first-time stranger intro!"
                else:
                    effective_prompt = "The player briefly stepped away or closed the dialogue window while you were speaking, and has now returned to talk with you again. Acknowledge their return naturally or ask what they need."
            else:
                eavesdrop_msgs = [m for m in short_mem if "overheard discussion" in str(m.get("text", "")).lower()]
                if eavesdrop_msgs:
                    effective_prompt = "The player has approached you directly right after you finished speaking with others nearby. Greet them naturally, transitioning smoothly from your previous conversation (e.g. 'Now then, sera, what can I do for you?', or 'Forgive me, I was just finishing up a wordâ€”what's on your mind?')."
                else:
                    effective_prompt = "Deliver an in-character initial greeting to the player character who has approached you. Introduce yourself or greet them naturally based on your disposition, race, faction, and location. Do NOT act like you already had an ongoing conversation with them."
        npc_mem["short_term"].append({"role": "user", "text": effective_prompt})
        handle_compression(api_key, model_name, world_id, npc_name, npc_mem, False)
    
    pers_summary, pers_goals = get_or_create_personality(api_key, model_name, world_id, npc_id, npc_name, entity_type)
    configs = prompt_generator.load_customization_files()
    knowledge_lines = _turn_knowledge_lines(world_id, prompt, narrator_mem, npc_mem, npc_id)

    # Detect repeating anchor words across recent turns to debounce loops (E7)
    forbidden_words = []
    if npc_mem.get("short_term"):
        recent_text = " ".join([m.get("text", "").lower() for m in npc_mem["short_term"][-4:] if isinstance(m, dict)])
        candidate_words = ["mud", "boots", "damp", "swamp", "linens", "mildew", "shoes", "ruined", "sewer", "socks", "wet", "rain"]
        for cw in candidate_words:
            if recent_text.count(cw) >= 2:
                forbidden_words.append(cw)

    if is_narrator:
        dm_state = load_dm_state(world_id)
        try:
            player_status = load_player_status_from_env_json(world_id)
        except Exception:
            player_status = ("the player", "wanderer", "survivor", "none", "none")
        dm_prompt, dm_title = prompt_generator.get_dynamic_dm_prompt(world_id, dm_state, player_status, configs)
        sys_prompt_lines = [dialogue_context.build_scene_description_prompt(
            dm_prompt=dm_prompt,
            custom_sys_prompt=custom_sys_prompt,
            env_context=format_environment_context(world_id),
            action_log=action_log,
            quest_log=quest_log,
            configs=configs,
        )] + knowledge_lines
        final_sys_prompt = "\n".join(sys_prompt_lines)
        narrator_mem["short_term"].append({"role": "user", "text": prompt + "\nDo NOT repeat previous scene descriptions. Focus on new ambient sights, sounds, wildlife, or subtle NPC movements."})
        prompt_generator.write_prompt_logic_info(world_id, final_sys_prompt, narrator_mem["short_term"], prompt)
        
        reply = call_gemini_api(api_key, model_name, final_sys_prompt, narrator_mem["short_term"])
        reply = clean_utf8_to_ansi(reply)
        
        if not reply:
            return json.dumps({"done": True, "status": "error", "error": "local model returned empty scene content"})
            
        clean_reply = reply.strip()
        console.feed(f"Scene: {clean_reply}")
        narrator_mem["short_term"].append({"role": "model", "text": clean_reply})
        handle_compression(api_key, model_name, world_id, "Narrator", narrator_mem, True)
        save_memory(world_id, "Narrator", narrator_mem)
        
        try:
            quest_log = load_quest_log(world_id)
            quest_log["short_term"].append(f"Journal: Scene Description: {clean_reply}")
            compress_quest_log(api_key, model_name, world_id, quest_log)
            save_quest_log(world_id, quest_log)
            print(f"[AI CORE JOURNAL] Logged manual scene description to Quest Journal: {clean_reply}")
        except Exception as ex:
            print(f"[AI CORE ERROR] Failed to log manual scene description to Quest Journal: {ex}")
            
        return json.dumps({
            "done": True,
            "reply": clean_reply,
            "display_name": "Scene",
            "subtitle": {"speaker": "Scene", "text": clean_reply},
        })
    else:
        # A conversation keeps one fixed system prompt, so each request extends the previous
        # one and a local model server reuses its cache (sentient_core.conversation). What
        # changes during it travels in the turn message (sentient_core.dialogue_context).
        history = npc_mem.get("short_term") or [{"role": "user", "text": prompt}]
        latest = history[-1]
        latest_text = latest.get("text", "") if isinstance(latest, dict) else str(latest)
        speaker = dialogue_context.Speaker(
            npc_id=str(npc_id),
            name=npc_name,
            is_creature=str(entity_type).strip().lower() == "creature",
            personality=(pers_summary or "", pers_goals or ""),
            canon=prompt_generator.get_canonical_npc_lore(str(raw_npc_id or "").split("#", 1)[0], raw_npc_name),
        )
        _system_turn_prefixes = (
            "deliver an in-character initial greeting",
            "the player previously said goodbye",
            "the player briefly stepped away",
            "the player has approached you directly right after",
        )
        recent_spoken = tuple(
            str(m.get("text", ""))
            for m in history[-5:-1]
            if isinstance(m, dict)
            and not str(m.get("text", "")).strip().lower().startswith(_system_turn_prefixes)
        )

        def _repeat_key(value):
            """Normalize enough to catch a replay without rejecting natural overlap."""
            return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()

        def _repeats_recent(value):
            current = _repeat_key(value)
            if len(current) < 40:
                return False
            return any(
                current == previous
                or (len(previous) >= 40 and (current in previous or previous in current))
                for previous in (_repeat_key(item) for item in recent_spoken)
                if previous
            )

        _npc_mind_bind(api_key, model_name)  # npc-engine
        turn = dialogue_context.Turn(
            text=prompt,
            greeting=prompt.strip().lower() in ("greet the player.", "greet the player"),
            recent=recent_spoken,
        )
        observation = _dialogue_observation(request_data)
        session_key = (world_id, str(npc_id))
        session_signature = conversation_signature(npc_id, request_data)
        session = _conversations.resume(session_key, session_signature, fingerprint(history[:-1]))
        new_conversation = session is None
        if new_conversation:
            dm_notes_block = dm_director.build_dm_direction(
                world_id,
                str(npc_id),
                speaker.name,
                observation,
                is_creature=speaker.is_creature,
            )
            context = dialogue_context.start_context(
                speaker,
                observation,
                npc_mem,
                action_log,
                quest_log,
                configs,
                turn,
                custom_sys_prompt,
                dm_direction=dm_notes_block,
            )
            session = _conversations.start(
                session_key, session_signature, context.system_prompt, knowledge_lines, context=context
            )
            earlier, updates, lookups = dialogue_context.conversation_messages(history[:-1]), [], knowledge_lines
        else:
            earlier = session.messages
            updates = dialogue_context.continue_context(
                session.context, speaker, observation, npc_mem, action_log, configs, turn
            )
            lookups = _conversations.take_new_knowledge(session, knowledge_lines)
        final_sys_prompt = session.system_prompt
        if not is_narrator and _le_known_structured_model(model_name):
            final_sys_prompt += ("\nPublic game occupation: "+_le_public_role(raw_npc_id)+
                ". Never claim recent purchases, meals, kitchen conditions, customers, debts, wages, prior events, or third-party schedules without exact current evidence. "
                "There is no verified live merchant catalog, room availability or tariff in this request. Do not quote a current rate, assert a free bed or list food on the menu. "
                "Conditional services if stock or rooms are available, proposed bargaining and role-specific opinions are allowed; no invented sensory observations. Class or faction is not a current command, title, shift or duty; state training or a verified public trade instead.")
        if not is_narrator:
            if _le_known_structured_model(model_name):
                final_sys_prompt += "\nOne or two naturally spoken sentences. Answer the actual question; a concrete next step or pointed opinion matters more than invented detail. Keep valid action tags separate."
            else:
                final_sys_prompt += "\nGive two spoken lines of 18-28 words each. Ground the answer in your own experience and relevant local lore. No banter. Give a reason or consequence instead of filler. Keep action tags separate."
        lesson_note = ""
        if command == "dialogue" and not turn.greeting and not speaker.is_creature:
            teacher = observation.get("target") or {}
            canon = speaker.canon or {}
            role = " ".join(str(value or "") for value in (
                speaker.name, teacher.get("class"), canon.get("class"), canon.get("occupation"), canon.get("services"),
            ))
            lesson_note = lesson_turn(
                (str(world_id), str(npc_id)), turn.text, role,
                available=not bool(request_data.get("in_combat") or target_data_init.get("in_combat")
                                   or target_data_init.get("hostile")),
            )
        stop = _dialogue_interrupts.stopped
        feature_notes, feature_cue, invited, journal_place, truce_action = [], "", None, "", None
        if command == "dialogue" and not speaker.is_creature and not turn.greeting:
            feature_notes, feature_cue, invited, journal_place, truce_action = _feature_turn(
                request_data, observation, npc_id, speaker, npc_mem, turn.text,
            )
        guided_turn = bool(lesson_note or feature_cue)
        turn_notes = updates + lookups + feature_notes + ([lesson_note] if lesson_note else [])
        if command == "dialogue" and not speaker.is_creature and not turn.greeting:
            try:
                adapter = _world.engine().adapter
                named_places = adapter.public_places_mentioned(turn.text)
                cards = adapter.public_place_records(named_places, limit=3) if named_places else {}
                if cards:
                    turn_notes.append(
                        "Indexed public place records (not personal memory, current conditions, quest progress, "
                        "or proof of a visit): " + " / ".join(
                            f"{card['place']} ({card['source']}): {card['fact']}" for card in cards.values()
                        ) + ". Use only what your role could plausibly know. Do not invent a route or event."
                    )
            except (OSError, sqlite3.Error, _world.we.WorldEngineError) as exc:
                print(f"[NPC LORE] Cannot resolve public game places for {npc_id}: {exc}")

        if command == "dialogue" and turn.text and not turn.greeting and not guided_turn:
            turn_notes.append(
                "Respond to the player's latest meaning first, in your own voice. Resolve short follow-ups "
                "from the previous exchange. Use current observations over earlier claims. If unsure, "
                "ask a specific question or admit uncertainty. Let your relationship shape the reply."
            )
        if not is_narrator and _le_known_structured_model(model_name):
            turn_notes.append(_le_positive_affordance(_le_public_role(raw_npc_id),
                str(request_data.get("active_cell") or (request_data.get("player_data") or {}).get("cell") or "")))
            trade_note=_le_trade_affordance(turn.text, request_data)
            if trade_note:
                turn_notes.append(trade_note)
        turn_text = compose_turn_message(latest_text, turn_notes, forbidden_words)
        request_history = earlier + [{"role": "user", "text": turn_text}]
        print(
            f"[SENTIENT CONTEXT] npc={npc_id} conversation={'new' if new_conversation else 'continued'} "
            f"groups={','.join(sorted(session.context.groups)) or 'none'} "
            f"system_chars={len(final_sys_prompt)} turn_chars={len(turn_text)}"
        )
        prompt_generator.write_prompt_logic_info(world_id, final_sys_prompt, request_history, prompt)

        _feed_player_turn(request_data, prompt, speaker.name, turn.greeting)
        reply_started = time.perf_counter()

        voice_is_enabled = sentient_voice.VOICE_CONFIG.get("tts_enabled", False) and request_data.get("voice_enabled", True)
        target_data_stream = request_data.get("target_data") or {}
        if not isinstance(target_data_stream, dict) or not target_data_stream.get("race"):
            env_target = load_target_stats_from_env(world_id, npc_id) or {}
            if isinstance(env_target, dict):
                merged_td = dict(env_target)
                if isinstance(target_data_stream, dict):
                    merged_td.update({k: v for k, v in target_data_stream.items() if v})
                target_data_stream = merged_td
            else:
                target_data_stream = {}
        canon_info = speaker.canon if isinstance(getattr(speaker, "canon", None), dict) else {}
        stream_creature_type = str(target_data_stream.get("creature_type") or "").strip()
        stream_race = _infer_actor_race(
            raw_npc_id,
            raw_npc_name,
            target_data_stream.get("race") or canon_info.get("race") or "",
            entity_type,
            creature_type=stream_creature_type,
        )
        stream_gender = (
            "creature"
            if speaker.is_creature
            else (target_data_stream.get("gender") or canon_info.get("gender") or "m")
        )
        stream_creature_key = str(raw_npc_id or npc_id).split("#", 1)[0] if speaker.is_creature else None
        stream_voice_type = str(target_data_stream.get("voice_type") or "").strip() or None
        stream_npc_id = str(npc_id or "").split("#", 1)[0] or None
        stream_req_id = str(request_data.get("request_id", ""))
        streamed_sentences = []
        repeat_streamed = [False]

        def _on_dialogue_sentence(raw_sentence: str) -> None:
            if not is_narrator and len(streamed_sentences) >= 2:
                return
            if stop():
                return
            clean_s = clean_dialogue_text(raw_sentence, speaker.name, world_id)
            if not clean_s:
                return
            clean_s = _npc_mind_review(speaker, clean_s, prompt)  # npc-engine: second pass on each sentence
            if not clean_s:
                return
            if not is_narrator:
                clean_s = lore_check.validate(clean_s, speaker.name, world_id, request_data)
            if not clean_s:
                return
            if _repeats_recent(clean_s):
                repeat_streamed[0] = True
                print(f"[AI CORE REPEAT GUARD] Suppressed streamed replay for '{speaker.name}': {clean_s}")
                return
            idx = len(streamed_sentences)
            audio_file = None
            audio_duration = None
            if voice_is_enabled:
                try:
                    audio_file = sentient_voice.generate_npc_speech(
                        clean_s,
                        npc_name=speaker.name,
                        race=stream_race,
                        gender=stream_gender,
                        creature_key=stream_creature_key,
                        creature_type=stream_creature_type or None,
                        voice_type=stream_voice_type,
                        npc_id=stream_npc_id,
                        req_id=f"{stream_req_id}_s{idx}",
                    )
                    if audio_file:
                        dur = sentient_voice.get_audio_duration_seconds(audio_file)
                        if dur and dur > 0:
                            audio_duration = dur
                except Exception as v_err:
                    print(f"[AI VOICE WARNING] Streamed sentence {idx} TTS failed for '{speaker.name}': {v_err}")
            item = {"index": idx, "speaker": speaker.name, "text": clean_s}
            if not is_narrator:
                item["speaker_id"] = target_instance_id or npc_id
            if audio_file:
                item["audio_file"] = audio_file
            if audio_duration:
                item["audio_duration"] = audio_duration
            streamed_sentences.append(item)
            game_ipc.emit_stream_sentence(idx, speaker.name, clean_s, audio_file, audio_duration,
                                          speaker_id=item.get("speaker_id"))

        on_sentence_cb = _on_dialogue_sentence if not guided_turn and LLM_CONFIG.get("provider") == "local" else None
        factual_reply = (_le_factual_occupation_reply(prompt,request_data) if command == "dialogue" and not is_narrator and not speaker.is_creature and not turn.greeting and _le_known_structured_model(model_name) else None)
        reply = factual_reply if factual_reply is not None else call_gemini_api(
            api_key,
            model_name,
            final_sys_prompt,
            request_history,
            max_tokens=220,
            on_sentence=on_sentence_cb,
            should_stop=stop,
        )
        if stop():
            raise StreamStopped()
        reply = clean_utf8_to_ansi(reply)
        reply = reply if factual_reply is not None else _npc_mind_finish(speaker, reply, streamed_sentences if on_sentence_cb else None, prompt)  # npc-engine

        if factual_reply is None and (repeat_streamed[0] or _repeats_recent(reply)):
            print(f"[AI CORE REPEAT GUARD] Retrying repeated reply for '{speaker.name}'")
            streamed_sentences.clear()
            retry_history = request_history + [{
                "role": "user",
                "text": (
                    "RESPONSE QUALITY CHECK: your draft repeated a line this character already said. "
                    "Answer the player's newest message with a fresh, in-character response. "
                    "Do not reuse or closely paraphrase any recent line."
                ),
            }]
            reply = call_gemini_api(
                api_key,
                model_name,
                final_sys_prompt,
                retry_history,
                max_tokens=350,
                on_sentence=None,
                should_stop=stop,
            )
            if stop():
                raise StreamStopped()
            reply = clean_utf8_to_ansi(reply)
            if _repeats_recent(reply):
                reply = _npc_mind_deflect(speaker)  # npc-engine: an in-character deflection, not silence
        
        if not is_narrator and _le_known_structured_model(model_name) and (_le_unattested_incident(reply) or _le_unverified_service_claim(reply, request_data) or _le_direct_role_claim_rejected(reply,request_data)):
            print("[LE CLOUD DIRECT] rejected unsupported stock, tariff, room, sensory, recent incident or occupation/duty claim")
            return json.dumps({"done":True,"status":"error","error":"unsupported stock, tariff, room, sensory, recent incident or occupation/duty claim","reply":"","actions":[],"commands":[]})
        lua_cmds = []
        requested_items = []
        offered_items = []
        if not reply:
            provider_name = LLM_CONFIG.get("provider", "local")
            if provider_name == "local":
                unavail_msg = "AI provider unavailable (start local model server on 127.0.0.1:1234). Your game state and memory remain safe."
            else:
                unavail_msg = "AI provider unavailable. Your game state and memory remain safe."
            console.feed(f"{unavail_msg} ({time.perf_counter() - reply_started:.1f} s)", "warn")
            return json.dumps({
                "done": True,
                "status": "provider_unavailable",
                "reply": unavail_msg,
                "display_name": PROFILE.display_name,
                "subtitle": {"speaker": PROFILE.display_name, "text": unavail_msg},
                "commands": [],
                "actions": [],
            })
        else:
            reply, lua_cmds, requested_items, offered_items = process_npc_action_tags(reply, npc_name)
            if guided_turn:
                lua_cmds, requested_items, offered_items = [], [], []
            # Drop service actions this game or this speaker cannot honestly perform (Morrowind parity).
            from sentient_core.actions import validate_engine_actions as _validate_engine_actions
            _speaker_info = request_data.get("target_data") if isinstance(request_data.get("target_data"), dict) else None
            lua_cmds, _dropped_actions = _validate_engine_actions(lua_cmds, _speaker_info)
            for _why in _dropped_actions:
                print(f"[AI CORE ACTION] Dropped for {npc_name}: {_why}")
            reply = re.sub(r'\[\s*(?:GIVE|REQUEST)_ITEM\s*:\s*[^\]]+\]', '', reply, flags=re.IGNORECASE).strip()
            reply = clean_dialogue_text(reply, npc_name, world_id)

            if not is_narrator and on_sentence_cb is None and reply:
                reply = lore_check.validate(reply, npc_name, world_id, request_data)
            if not is_narrator:
                if streamed_sentences:
                    reply = " ".join(item["text"] for item in streamed_sentences[:2])
                else:
                    reply = " ".join(re.split(r"(?<=[.!?])\s+|\n+", reply.strip(), maxsplit=2)[:2])

        # Heuristic Intent Fallback for Gold & Item Transactions
        # If the NPC and player discuss handing over gold or an item, but the model omitted the bracketed tag:
        p_lower = str(prompt).lower().strip()
        r_lower = str(reply).lower().strip()

        # Ignore completion notices from the engine so they don't trigger continuous transaction demands!
        is_trans_notice = any(p_lower.startswith(p) for p in [
            "the player handed over", "the player refused", "the player accepted",
            "the player declined", "the player gave", "accepted ", "refused to give", "declined "
        ])

        if not guided_turn and not requested_items and not offered_items and not is_narrator and not is_trans_notice:
            WORD_TO_NUM = {
                "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20,
                "twenty-five": 25, "thirty": 30, "forty": 40, "fifty": 50,
                "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
                "few": 15, "couple": 2, "some": 10, "handful": 25
            }

            def _extract_count(txt, default_val=10):
                m = re.search(r'\b(\d+)\b', txt)
                if m:
                    try:
                        v = int(m.group(1))
                        if v > 0:
                            return v
                    except (ValueError, TypeError):
                        pass
                for word, num in WORD_TO_NUM.items():
                    if re.search(r'\b' + re.escape(word) + r'\b', txt):
                        return num
                return default_val

            # 1. Currency & item terms & phrases
            _CAPS_IDS = {PROFILE.currency_edid.lower(), "caps001", "gold001", "gold_001", "0000000f", "0x0000000f"}
            _CURRENCY_NAMES = {"bottle caps", "bottle cap", "caps", "gold", "septims", PROFILE.currency_plural.lower()}

            def _inv_id(it):
                return str(it.get("id") or it.get("recordId") or it.get("formId") or "").strip()

            def _inv_qty(it):
                raw_q = it.get("count") if it.get("count") is not None else it.get("quantity")
                try:
                    return int(raw_q or 0)
                except (ValueError, TypeError):
                    return 0

            def _has_word(txt, term):
                return bool(term and re.search(r"\b" + re.escape(term) + r"\b", txt))

            gold_terms = ["gold", "cap", "caps", "bottle cap", "bottle caps", "septim", "septims", "gold", "coin", "coins", "coin", "coins", "money", "cash", "pouch", "bribe", "payment"]
            player_offer_verbs = ["take", "give", "here", "heres", "here's", "hold", "holding", "ghold", "gholding", "hand", "handing", "pay", "paying", "offer", "offering", "for you"]
            npc_demand_terms = ["hand those", "hand them", "hand over", "let me see", "let's see", "drop those", "drop them", "into my hand", "into my palm", "in my hand", "in my palm", "give me", "bring them", "bring me", "pay me", "pay up", "see those caps", "see that gold", "your caps", "those bottle caps", "that gold", "hand it over", "costs", "price is", "pay for"]
            npc_offer_terms = ["take these few", "take these caps", "take this gold", "take these bottle caps", "take these coins", "take this as", "here are some caps", "here is some gold", "a token of my", "token of my gratitude", "token of my immense gratitude", "accept this gift", "accept these caps", "accept this token", "for your trouble", "for your help", "reward for", "take this reward", "take this for your"]

            player_inv = request_data.get("player_data", {}).get("inventory", [])
            player_gold_count = 0
            for it in player_inv:
                if _inv_id(it).lower() in _CAPS_IDS or str(it.get("name", "")).strip().lower() in _CURRENCY_NAMES:
                    player_gold_count = _inv_qty(it)
                    break

            target_inv = request_data.get("target_data", {}).get("inventory", [])
            target_gold_count = 0
            for it in target_inv:
                if _inv_id(it).lower() in _CAPS_IDS or str(it.get("name", "")).strip().lower() in _CURRENCY_NAMES:
                    target_gold_count = _inv_qty(it)
                    break

            # A. NPC offers money to player (e.g. rewarding or thanking the player)
            npc_offering_gold = any(term in r_lower for term in npc_offer_terms) or (
                any(_has_word(r_lower, t) for t in gold_terms)
                and any(w in r_lower for w in ["token", "gratitude", "reward", "lifesaver", "here, take", "please, take", "take these", "accept this"])
            )
            if npc_offering_gold:
                parsed_c = _extract_count(r_lower, default_val=20)
                if target_gold_count > 0:
                    parsed_c = min(parsed_c, target_gold_count)
                offered_items = [{"id": PROFILE.currency_edid, "name": PROFILE.currency_plural.title(), "count": max(1, parsed_c)}]
                print(f"[AI CORE HEURISTIC] Detected NPC caps offer/reward intent (count={parsed_c}): auto-attaching [GIVE_ITEM: {PROFILE.currency_edid}, {parsed_c}]")

            # B. NPC offers specific items from target inventory to player
            if not offered_items and target_inv:
                _npc_offer_phrases = ("here, take", "here is", "here's", "here are", "take this", "take these", "for you")
                _npc_offer_words = ("take", "accept", "reward", "gift", "keep")
                has_offer_intent = any(p in r_lower for p in _npc_offer_phrases) or any(_has_word(r_lower, w) for w in _npc_offer_words)
                if has_offer_intent:
                    for it in target_inv:
                        raw_id = _inv_id(it)
                        it_id = raw_id.lower()
                        it_name = str(it.get("name", "")).strip().lower()
                        if not raw_id or it_id in _CAPS_IDS or it_name in _CURRENCY_NAMES or is_protected_quest_item(it_id):
                            continue
                        name_match = len(it_name) >= 3 and _has_word(r_lower, it_name)
                        id_match = len(it_id) >= 4 and _has_word(r_lower, it_id)
                        if name_match or id_match:
                            print(f"[AI CORE HEURISTIC] Detected NPC item offer for '{it_name or raw_id}': auto-attaching [GIVE_ITEM: {raw_id}, 1]")
                            offered_items = [{"id": raw_id, "name": it.get("name") or raw_id, "count": 1}]
                            break

            # C. Player offers money to NPC OR NPC demands money from player
            if not offered_items:
                is_future_conditional = bool(
                    re.search(r"\b(?:if|when|once|later|tomorrow|hour|i'll|i will|would)\b", p_lower)
                )
                player_offered_gold = (not is_future_conditional) and (
                    (any(_has_word(p_lower, t) for t in gold_terms) and any(_has_word(p_lower, v) for v in player_offer_verbs))
                    or any(phrase in p_lower for phrase in ["here you go", "take them", "take it", "take these", "hold them", "holding them", "gholding them"])
                )

                npc_wants_gold = any(term in r_lower for term in npc_demand_terms) or (
                    any(_has_word(r_lower, t) for t in ["gold", "cap", "caps", "bottle cap", "bottle caps", "septim", "septims", "gold", "coin", "coins", "coin", "coins"]) and any(_has_word(r_lower, w) for w in ["hand", "give", "see", "bring", "drop", "palm", "purse", "cost", "fee"])
                )

                if (player_offered_gold or npc_wants_gold) and player_gold_count > 0:
                    count = _extract_count(p_lower, default_val=0)
                    if count == 0:
                        count = _extract_count(r_lower, default_val=10)
                    count = max(1, min(count, player_gold_count))
                    print(f"[AI CORE HEURISTIC] Detected caps request/transfer intent (count={count}): auto-attaching [REQUEST_ITEM: {PROFILE.currency_edid}, {count}]")
                    requested_items = [{"id": PROFILE.currency_edid, "name": PROFILE.currency_plural.title(), "count": count}]

            # D. Item transfer heuristic for items currently in player inventory
            if not requested_items and not offered_items and player_inv:
                _player_offer = any(_has_word(p_lower, v) for v in player_offer_verbs)
                _npc_req = any(p in r_lower for p in ("let me see", "give me")) or any(_has_word(r_lower, w) for w in ("hand", "give", "bring", "drop"))
                for it in player_inv:
                    raw_id = _inv_id(it)
                    it_id = raw_id.lower()
                    it_name = str(it.get("name", "")).strip().lower()
                    if not raw_id or it_id in _CAPS_IDS or it_name in _CURRENCY_NAMES or is_protected_quest_item(it_id):
                        continue
                    p_match_item = (len(it_name) >= 3 and _has_word(p_lower, it_name)) or (len(it_id) >= 4 and _has_word(p_lower, it_id))
                    r_match_item = len(it_name) >= 3 and _has_word(r_lower, it_name)
                    if p_match_item and _player_offer:
                        print(f"[AI CORE HEURISTIC] Detected player item offer for '{it_name or raw_id}': auto-attaching [REQUEST_ITEM: {raw_id}, 1]")
                        requested_items = [{"id": raw_id, "name": it.get("name") or raw_id, "count": 1}]
                        break
                    elif r_match_item and _npc_req:
                        print(f"[AI CORE HEURISTIC] Detected NPC item request for '{it_name or raw_id}': auto-attaching [REQUEST_ITEM: {raw_id}, 1]")
                        requested_items = [{"id": raw_id, "name": it.get("name") or raw_id, "count": 1}]
                        break

        # Proposal only: the native executor must separately verify stock on accept.
        # Reject a false offer before dialogue/memory/voice delivery, not after enrichment.
        if is_trans_notice:
            requested_items, offered_items = [], []
        else:
            requested_items, offered_items, trade_errors = actions.validate_trade_proposals(
                requested_items, offered_items, request_data
            )
            if trade_errors:
                for reason in trade_errors:
                    print(f"[AI CORE TRADE] Rejected unverified proposal: {reason}")
                return json.dumps({"done": True, "status": "error", "error": "; ".join(trade_errors),
                                   "reply": "", "commands": [], "actions": []})

        # Enrich requested and offered items with clean, human-readable display names
        if requested_items:
            for it in requested_items:
                if "name" not in it or not it["name"] or it["name"] == it.get("id"):
                    it["name"] = resolve_item_name(world_id, it.get("id", ""))
        if offered_items:
            for it in offered_items:
                if "name" not in it or not it["name"] or it["name"] == it.get("id"):
                    it["name"] = resolve_item_name(world_id, it.get("id", ""))
            
        console.feed(f"{speaker.name}: {reply}  ({time.perf_counter() - reply_started:.1f} s)", "npc")
        for verb, items in (("asks for", requested_items), ("offers", offered_items)):
            if items:
                listed = ", ".join(f"{it.get('name') or it.get('id')} x{it.get('count', 1)}" for it in items)
                console.feed(f"{speaker.name} {verb} {listed}.", "quiet")

        companion_line = (
            _companion_comment(api_key, model_name, world_id, request_data, invited, speaker, prompt, reply, stop)
            if invited else None
        )
        if stop():
            raise StreamStopped()
        npc_mem["short_term"].append({"role": "model", "text": reply})
        save_memory(world_id, npc_id, npc_mem)
        _conversations.finish_turn(
            session_key, session, request_history, reply,
            fingerprint(load_memory(world_id, npc_id).get("short_term", [])),
        )
        
        display_name = speaker.name
        if truce_action:
            lua_cmds.append(truce_action)
        engine_actions = [cmd for cmd in lua_cmds if isinstance(cmd, dict) and cmd.get("action")]
        active_cell_live = (
            (request_data.get("player_data") or {}).get("cell")
            or request_data.get("active_cell")
            or ""
        )
        p_name_live = (request_data.get("player_data") or {}).get("name") or load_player_status_from_env_json(world_id)[0]
        # Deterministically record unforgettable permanent memories immediately (0 extra GPU tokens)
        perm_added = False
        mind = _npc_mind.mind()
        for fact in dm_director.extract_permanent_memories(
            player_name=p_name_live,
            npc_name=display_name,
            prompt_text=prompt,
            engine_actions=engine_actions,
            active_cell=active_cell_live,
        ):
            if dm_director.append_permanent_memory(npc_mem, fact):
                perm_added = True
                if mind:
                    _npc_mind.safe(mind.journal_note, "Conversation", display_name, active_cell_live, fact)
        if mind and lesson_note.startswith("The player's answer was"):
            _npc_mind.safe(mind.journal_note, "Lesson", display_name, journal_place, "Practiced a local trade with " + display_name + ".")
        if perm_added:
            save_memory(world_id, npc_id, npc_mem)

        for act_obj in engine_actions:
            act_kind = str(act_obj.get("action") or "").lower()
            if act_kind == "organic_quest":
                q_title = act_obj.get("title") or "Local Task"
                q_obj = act_obj.get("objective") or ("Speak with " + display_name)
                try:
                    persist_organic_quest_seed(
                        world_id,
                        {
                            "title": q_title,
                            "description": q_obj,
                            "giver_npc_id": str(npc_id),
                            "status": "offered",
                            "location": active_cell_live,
                            "stakes": q_obj,
                        },
                    )
                    from sentient_core.web_panel import ControlPanelBackend
                    ControlPanelBackend(os.getcwd()).create_organic_quest(
                        world_id,
                        {
                            "title": q_title,
                            "giver_entity_id": str(npc_id),
                            "objectives": [q_obj],
                            "location": active_cell_live,
                        },
                    )
                    dm_director.record_world_chronicle(world_id, f"{display_name} tasked {p_name_live} with '{q_title}'.", scope="local")
                except Exception as q_err:
                    print(f"[AI CORE QUEST WARNING] Could not persist organic quest: {q_err}")
            elif act_kind == "complete_quest":
                q_title = str(act_obj.get("title") or "").strip()
                if q_title:
                    dm_director.complete_organic_quest(world_id, q_title, completed_by=p_name_live)
                    ql_cur = load_quest_log(world_id)
                    j_done = f"Journal: Completed '{q_title}' for {display_name}."
                    if j_done not in ql_cur.get("short_term", []):
                        ql_cur.setdefault("short_term", []).append(j_done)
                        save_quest_log(world_id, ql_cur)
            elif act_kind == "crime":
                dm_director.record_world_chronicle(world_id, f"{display_name} reported {p_name_live} for a crime in {active_cell_live or 'town'}.", scope="local")
                dm_director.update_player_legend(world_id, deed=f"Reported for crime by {display_name}")
            elif act_kind == "ai_combat":
                dm_director.record_world_chronicle(world_id, f"{display_name} attacked {p_name_live} in {active_cell_live or 'town'}.", scope="local")
            elif act_kind == "faction_join":
                fac_id = str(act_obj.get("faction_id") or "").strip()
                if fac_id:
                    dm_director.record_world_chronicle(world_id, f"{p_name_live} joined {fac_id} through {display_name}.", scope="regional")
                    dm_director.update_player_legend(world_id, deed=f"Inducted into {fac_id}")
            elif act_kind == "faction_promote":
                fac_id = str(act_obj.get("faction_id") or "").strip()
                if fac_id:
                    dm_director.record_world_chronicle(world_id, f"{p_name_live} was promoted in {fac_id} by {display_name}.", scope="regional")
                    dm_director.update_player_legend(world_id, deed=f"Promoted in {fac_id}")

        res_dict = {
            "done": True,
            "reply": reply,
            "display_name": display_name,
            "speaker_id": "" if is_narrator else (target_instance_id or npc_id),
            "subtitle": {"speaker": display_name, "text": reply},
            "commands": lua_cmds,
            "actions": engine_actions,
        }
        if streamed_sentences:
            res_dict["sentences"] = streamed_sentences
        if player_text:
            res_dict["player_text"] = player_text
        if requested_items:
            res_dict["requested_items"] = requested_items
            res_dict["requested_item"] = requested_items[0]
        if offered_items:
            res_dict["offered_items"] = offered_items

        # Voice Synthesis Hook (NPC and Player)
        voice_is_enabled = sentient_voice.VOICE_CONFIG.get("tts_enabled", False) and request_data.get("voice_enabled", True)
        p_clean = prompt.strip().lower()
        is_system_prompt = (
            is_narrator or
            p_clean == "" or
            p_clean in ["voice", "greeting", "dialogue", "greet the player.", "greet the player"] or
            p_clean.startswith("[") or
            p_clean.startswith("the player ") or
            p_clean.startswith("the player") or
            p_clean.startswith("player ") or
            p_clean.startswith("greet the player") or
            p_clean.startswith("describe what you observe") or
            p_clean.startswith("speak a short") or
            p_clean.startswith("deliver an in-character") or
            p_clean.startswith("witnessed ") or
            p_clean.startswith("overheard ")
        )
        is_player_spoken = not is_system_prompt

        if voice_is_enabled:
            # 1. Player Spoken Dialogue Voiceover (only for player_speak/auto-speak mode; not mic turns)
            try:
                is_player_speak_mode = str(request_data.get("mode") or "").strip().lower() == "player_speak"
                if is_player_spoken and is_player_speak_mode:
                    p_name, p_race, p_gender, _, _ = load_player_status_from_env_json(world_id)
                    clean_player_prompt = clean_dialogue_text(prompt, npc_name, world_id)
                    req_id_str = str(request_data.get("request_id", "req"))
                    p_audio_vfs = sentient_voice.generate_player_speech(clean_player_prompt, p_name, p_race, p_gender, f"p_{req_id_str}")
                    if p_audio_vfs:
                        res_dict["player_audio_file"] = p_audio_vfs
                        p_dur = sentient_voice.get_audio_duration_seconds(p_audio_vfs)
                        if p_dur and p_dur > 0:
                            res_dict["player_audio_duration"] = p_dur
                        print(f"[AI VOICE SUCCESS] Synthesized player 1-on-1 speech for '{p_name}' ({p_dur}s): {p_audio_vfs}")
            except Exception as pv_err:
                print(f"[AI VOICE WARNING] Player voice synthesis failed: {pv_err}")

            # 2. NPC Spoken Dialogue Voiceover (3D Positional on NPC)
            try:
                if not streamed_sentences and reply and reply != "..." and not is_narrator:
                    npc_race = stream_race
                    npc_gender = stream_gender
                    audio_vfs = sentient_voice.generate_npc_speech(
                        reply,
                        race=npc_race,
                        gender=npc_gender,
                        npc_name=npc_name,
                        creature_key=stream_creature_key,
                        creature_type=stream_creature_type or None,
                        voice_type=stream_voice_type,
                        npc_id=stream_npc_id,
                        req_id=str(request_data.get("request_id", "")),
                    )
                    if audio_vfs:
                        res_dict["audio_file"] = audio_vfs
                        audio_duration = sentient_voice.get_audio_duration_seconds(audio_vfs)
                        if audio_duration and audio_duration > 0:
                            res_dict["audio_duration"] = audio_duration
            except Exception as v_err:
                print(f"[AI VOICE WARNING] Voice synthesis failed for '{npc_name}': {v_err}")

        # Post-dialogue background compression & DM action logging
        # Running this asynchronously prevents blocking the player UI while compression prompts execute!
        def _bg_post_process():
            try:
                handle_compression(api_key, model_name, world_id, npc_name, npc_mem, False)
                save_memory(world_id, npc_id, npc_mem)
                
                p_name, _, _, _, _ = load_player_status_from_env_json(world_id)
                action_text = f"{p_name} spoke with {npc_name}, who said: \"{reply}\""
                action_log["short_term"].append(action_text)
                handle_action_compression(api_key, model_name, world_id, action_log, custom_sys_prompt)
                save_action_log(world_id, action_log)

                # 1. Proximity overhearing for nearby NPCs
                nearby_list = request_data.get("nearby_entities") or []
                active_cell = request_data.get("active_cell") or request_data.get("player_data", {}).get("cell") or "the area"
                clean_p = clean_dialogue_text(prompt, npc_name, world_id)
                clean_r = clean_dialogue_text(reply, npc_name, world_id)
                
                is_valid_speech = bool(clean_p and not is_system_prompt)
                if is_valid_speech:
                    overhear_dialogue = f"[Overheard {p_name} and {npc_name} speaking nearby in {active_cell}]:\n{p_name}: \"{clean_p}\"\n{npc_name}: \"{clean_r}\""
                elif "handed over" in clean_p.lower() or "accepted" in clean_p.lower():
                    overhear_dialogue = f"[Witnessed {p_name} and {npc_name} trading in {active_cell}]: {p_name} and {npc_name} exchanged items. {npc_name}: \"{clean_r}\""
                else:
                    overhear_dialogue = f"[Overheard {npc_name} speaking to {p_name} in {active_cell}]: \"{clean_r}\""

                distribute_proximity_overhearing(
                    world_id=world_id,
                    nearby_entities=nearby_list,
                    exclude_ids=[npc_id, npc_name],
                    dialogue_entry_text=overhear_dialogue,
                    max_dist=1200.0,
                    event_desc=f"{p_name} & {npc_name} 1-on-1 dialogue in {active_cell}"
                )

                # 2. Player character persistent memory
                if is_valid_speech:
                    save_player_dialogue_memory(world_id, p_name, "user", f"I spoke to {npc_name}: \"{clean_p}\"")
                save_player_dialogue_memory(world_id, p_name, "model", f"{npc_name} said: \"{clean_r}\"")
            except Exception as bg_err:
                print(f"[AI CORE ERROR] Background post-process failed: {bg_err}")
                

        if companion_line:
            first = {"speaker": display_name, "speaker_id": target_instance_id, "text": reply}
            for key in ("audio_file", "audio_duration"):
                if key in res_dict:
                    first[key] = res_dict[key]
            res_dict["sentences"] = [first, companion_line]
            console.feed(f"{companion_line['speaker']}: {companion_line['text']}", "npc")
        bg_executor.submit(_bg_post_process)

        return json.dumps(res_dict)


def _bind_ipc_server(port=50007):
    """Own a loopback listener exclusively; never signal an unknown process."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(5)
        return listener
    except OSError as exc:
        listener.close()
        raise RuntimeError(f"Sentient Skyrim LE cannot own IPC port {port}; it is occupied or unavailable. Existing sessions were not contacted or stopped.") from exc


def start_ipc_services(api_key, model_name):
    """Bind the game IPC endpoints before any external model health check.

    The game must be able to reach the daemon while the provider is slow,
    unavailable, or being checked. Provider readiness is a request concern;
    it must never determine whether the local bridge is listening.
    """
    global should_shutdown, server_socket

    # Bind before touching readiness markers: a competing daemon may still own them.
    server_socket = _bind_ipc_server()
    ready_path = os.path.join(os.getcwd(), "daemon_ready.json")
    try:
        if os.path.exists(ready_path):
            os.remove(ready_path)
    except Exception:
        pass

    print("[AI CORE HUB] Python TCP Server Active. Listening on port 50007...")
    print("[AI CORE HUB] Press Ctrl+C at any time to stop the server.")

    try:
        from pathlib import Path
        from sentient_core import gameplay
        gameplay.write_engine_config(
            Path(os.getcwd()) / "Data" / PROFILE.xse_folder / "Plugins" / "Sentient" / "config"
        )
    except Exception as gp_err:
        print(f"[AI CORE WARNING] Failed to seed gameplay.json: {gp_err}")

    try:
        _live_map()  # start indexing the load order now, so the first place names and the map are ready
    except Exception as map_err:
        print(f"[AI CORE WARNING] Live map could not start: {map_err}")
    web_panel_url = ""
    try:
        from sentient_core.web_panel import start_web_control_panel
        panel_port = int(read_setting("WEB_PANEL_PORT") or "50008")
        panel_srv = start_web_control_panel(root=os.getcwd(), port=panel_port)
        if panel_srv is not None:
            web_panel_url = panel_srv.url
            print(f"[AI CORE HUB] Web Control Panel Active at {web_panel_url}")
            console.feed(f"Control panel: {web_panel_url}", log=False)
    except Exception as panel_err:
        print(f"[AI CORE WARNING] Web Control Panel could not start: {panel_err}")

    try:
        ready_payload = {
            "pid": os.getpid(),
            "port": 50007,
            "web_panel_url": web_panel_url,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "contract": PROFILE.ready_contract,
        }
        ready_tmp = ready_path + ".tmp"
        with open(ready_tmp, "w", encoding="utf-8") as ready_file:
            json.dump(ready_payload, ready_file, ensure_ascii=False)
        os.replace(ready_tmp, ready_path)
    except Exception as ready_error:
        print(f"[AI CORE ERROR] Could not publish daemon readiness: {ready_error}")

    should_shutdown = False
    _shutdown_ref[0] = False
    game_ipc.configure(
        shutdown_ref=_shutdown_ref,
        request_handler=process_request,
        extract_json_fn=extract_json_from_text,
        ingest_payload_fn=ingest_live_payload,
    )

    listener = threading.Thread(
        target=game_ipc.socket_listener_thread,
        args=(api_key, model_name, server_socket),
        name=f"{PROFILE.engine_tag.upper()}-TCP",
        daemon=True,
    )
    listener.start()
    # New Vegas has one active engine path (the xNVSE plugin over TCP); the
    # legacy MWSE/OpenMW file and log watchers stay unused.


_LOCAL_LLM_PROCESS = None
_LOCAL_LLM_STARTED_AT = 0.0
_LOCAL_AUX_PROCESSES = []


def _is_local_port_open(host: str, port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _parse_local_host_port(url: str, default_port: int = 1234) -> tuple[str, int]:
    m = re.search(r"://([^/:]+)(?::(\d+))?", str(url or ""))
    if not m:
        return ("127.0.0.1", default_port)
    host = m.group(1) or "127.0.0.1"
    port = int(m.group(2)) if m.group(2) else default_port
    return (host, port)


def _resolve_local_llm_exe() -> str:
    configured = (read_setting("LOCAL_LLM_EXE") or "").strip()
    if configured and os.path.isfile(configured):
        return configured
    home = os.path.expanduser("~")
    backends_dir = os.path.join(home, ".lmstudio", "extensions", "backends")
    if os.path.isdir(backends_dir):
        candidates = []
        for entry in os.listdir(backends_dir):
            exe_path = os.path.join(backends_dir, entry, "llama-server.exe")
            if os.path.isfile(exe_path):
                is_vulkan = 1 if "vulkan" in entry.lower() else 0
                candidates.append((is_vulkan, entry, exe_path))
        if candidates:
            candidates.sort(reverse=True)
            return candidates[0][2]
    return ""


def _resolve_local_llm_gguf(model_alias: str = "google/gemma-4-e2b") -> str:
    configured = (read_setting("LOCAL_LLM_GGUF") or read_setting("LOCAL_LLM_MODEL_PATH") or "").strip()
    if configured and os.path.isfile(configured):
        return configured
    home = os.path.expanduser("~")
    preferred = os.path.join(
        home,
        r".lmstudio\models\lmstudio-community\gemma-4-E2B-it-GGUF\gemma-4-E2B-it-Q4_K_M.gguf",
    )
    if os.path.isfile(preferred) and ("gemma-4-e2b" in (model_alias or "").lower() or not model_alias):
        return preferred
    models_dir = os.path.join(home, ".lmstudio", "models")
    if os.path.isdir(models_dir):
        tokens = [t for t in re.split(r"[^a-z0-9]+", (model_alias or "google/gemma-4-e2b").rsplit("/", 1)[-1].lower()) if t]
        fallback_gguf = ""
        for root_dir, _, files in os.walk(models_dir):
            for fname in files:
                lower = fname.lower()
                if not lower.endswith(".gguf") or lower.startswith("mmproj"):
                    continue
                full = os.path.join(root_dir, fname)
                if not fallback_gguf:
                    fallback_gguf = full
                if all(tok in lower for tok in tokens):
                    return full
        return fallback_gguf
    return ""


def _find_aux_tool_dir(env_key: str, subdir_name: str, required_paths: tuple[str, ...] = ()) -> str:
    """Resolve optional local tool folders via .env override or portable relative tools/ lookup."""
    env_val = str(read_setting(env_key) or os.environ.get(env_key, "") or "").strip()
    def ready(folder: str) -> bool:
        return os.path.isdir(folder) and all(os.path.isfile(os.path.join(folder, item)) for item in required_paths)

    if env_val and ready(env_val):
        return env_val
    base_dir = os.environ["SENTIENT_GAME_ROOT"]
    # Creation ports live below Steam\steamapps\common, while the shared
    # whisper/XTTS tools live at the workspace root.  Walk ancestors so this
    # remains portable across the three game roots and MO2 profiles.
    cursor = base_dir
    while True:
        candidate = os.path.join(cursor, "tools", subdir_name)
        if ready(candidate):
            return candidate
        parent = os.path.dirname(cursor)
        if parent == cursor:
            break
        cursor = parent
    return ""


def autostart_local_services() -> bool:
    """Auto-start local llama-server (and optional Whisper/XTTS services) if configured and not yet running."""
    global _LOCAL_LLM_PROCESS, _LOCAL_LLM_STARTED_AT
    import subprocess
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    # 1. Local Whisper GPU server (127.0.0.1:8080) when MIC_ENABLED=true
    try:
        if sentient_voice.VOICE_CONFIG.get("mic_enabled", True) and not _is_local_port_open("127.0.0.1", 8080):
            whisper_dir = _find_aux_tool_dir(
                "WHISPER_DIR", "whisper-gpu", ("build-ninja/bin/whisper-server.exe", "models/ggml-large-v3-turbo-q8_0.bin"),
            ) or _find_aux_tool_dir("WHISPER_DIR", "whisper")
            # A local build (build-ninja/bin) or the official whisper.cpp release zip the setup tool installs
            # into <game>/tools/whisper (Release/ or the folder itself), with whichever Whisper model it fetched.
            whisper_exe = next((c for c in (
                os.path.join(whisper_dir, "build-ninja", "bin", "whisper-server.exe"),
                os.path.join(whisper_dir, "Release", "whisper-server.exe"),
                os.path.join(whisper_dir, "bin", "whisper-server.exe"),
                os.path.join(whisper_dir, "whisper-server.exe"),
            ) if whisper_dir and os.path.isfile(c)), "")
            models_dir = os.path.join(whisper_dir, "models") if whisper_dir else ""
            whisper_model = os.path.join(models_dir, "ggml-large-v3-turbo-q8_0.bin") if whisper_dir else ""
            if whisper_dir and not os.path.isfile(whisper_model) and os.path.isdir(models_dir):
                found = sorted(f for f in os.listdir(models_dir) if f.startswith("ggml-") and f.endswith(".bin") and "silero" not in f)
                whisper_model = os.path.join(models_dir, found[0]) if found else whisper_model
            vad_model = os.path.join(models_dir, "ggml-silero-v6.2.0.bin") if whisper_dir else ""
            if whisper_dir and whisper_exe and os.path.isfile(whisper_model):
                w_log = open(os.path.join(whisper_dir, "whisper-server.log"), "w", encoding="utf-8")
                w_args = [
                    whisper_exe, "-m", whisper_model,
                    "--host", "127.0.0.1", "--port", "8080",
                    "-dev", "0", "-l", "en", "-bs", "5", "-t", "4", "-sns",
                ]
                if os.path.isfile(vad_model):
                    w_args.extend(["--vad", "-vm", vad_model])
                proc = subprocess.Popen(
                    w_args,
                    cwd=whisper_dir,
                    stdin=subprocess.DEVNULL,
                    stdout=w_log,
                    stderr=subprocess.STDOUT,
                    creationflags=create_no_window,
                )
                _LOCAL_AUX_PROCESSES.append(proc)
                print("[AI CORE HUB] Auto-started Whisper GPU speech-to-text server on 127.0.0.1:8080.")
    except Exception as w_err:
        print(f"[AI CORE WARNING] Whisper GPU autostart skipped: {w_err}")

    # 2. Local XTTS Voice Clone server (127.0.0.1:8021) when VOICE_OUTPUT_ENABLED=true
    try:
        if sentient_voice.VOICE_CONFIG.get("tts_enabled", True) and not _is_local_port_open("127.0.0.1", 8021):
            clone_dir = _find_aux_tool_dir(
                "VOICE_CLONE_DIR", "voice-clone", ("clone_server.py", "venv/Scripts/pythonw.exe"),
            )
            clone_script = os.path.join(clone_dir, "clone_server.py") if clone_dir else ""
            clone_py = os.path.join(clone_dir, "venv", "Scripts", "pythonw.exe") if clone_dir else ""
            if clone_dir and os.path.isfile(clone_script) and os.path.isfile(clone_py):
                proc = subprocess.Popen(
                    [clone_py, "-B", clone_script],
                    cwd=os.path.dirname(clone_script),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=create_no_window,
                )
                _LOCAL_AUX_PROCESSES.append(proc)
                print("[AI CORE HUB] Auto-started XTTS voice clone server on 127.0.0.1:8021.")
                console.feed("Voice clone & mic servers active. Hotkeys: [F6] Talk  [F7] Mic Toggle  [F8] Listen  [F10] Scene", "quiet", log=False)
    except Exception as c_err:
        print(f"[AI CORE WARNING] Voice clone autostart skipped: {c_err}")

    # 3. Local LLM server (llama-server.exe on 127.0.0.1:1234) when API_PROVIDER=local
    if os.environ.get("SENTIENT_MANAGE_LM_STUDIO") == "1":
        return False  # MO2 starts LM Studio while the daemon brings up the local voice services.
    if LLM_CONFIG.get("provider", "gemini") != "local":
        return False

    base_url = LLM_CONFIG.get("local_llm_url") or "http://127.0.0.1:1234/v1"
    host, port = _parse_local_host_port(base_url, 1234)
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    if _is_local_port_open(host, port):
        return True

    model_alias = LLM_CONFIG.get("local_llm_model") or "google/gemma-4-e2b"
    llama_exe = _resolve_local_llm_exe()
    model_gguf = _resolve_local_llm_gguf(model_alias)
    if not llama_exe or not model_gguf:
        print(f"[AI CORE WARNING] Could not auto-start local LLM: exe={llama_exe!r}, gguf={model_gguf!r}")
        return False

    try:
        log_path = os.path.join(os.path.dirname(llama_exe), "sentient-local-llm.log")
        try:
            log_handle = open(log_path, "w", encoding="utf-8")
        except OSError:
            log_handle = open(os.path.join(os.getcwd(), "local_llm_server.log"), "w", encoding="utf-8")

        llm_args = [
            llama_exe,
            "-m", model_gguf,
            "-dev", read_setting("LOCAL_LLM_DEVICE") or "Vulkan0",
            "-ngl", "all",
            "-c", read_setting("LOCAL_LLM_CTX") or "32768",
            "-fa", "on",
            "-np", "1",
            "--cache-ram", "2048",
            "-rea", "off",
            "--reasoning-format", "deepseek",
            "--reasoning-budget", "0",
            "--alias", model_alias,
            "--host", host,
            "--port", str(port),
        ]
        _LOCAL_LLM_PROCESS = subprocess.Popen(
            llm_args,
            cwd=os.path.dirname(llama_exe),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=create_no_window,
        )
        _LOCAL_LLM_STARTED_AT = time.monotonic()
        print(f"[AI CORE HUB] Auto-starting local model '{model_alias}' on {host}:{port} via {llama_exe}...")
        console.feed(f"Starting local model {model_alias} on GPU...", "quiet", log=False)
        return True
    except Exception as exc:
        print(f"[AI CORE WARNING] Failed to auto-start local model '{model_alias}': {exc}")
        return False


def wait_for_autostarted_local_llm(timeout: float = 25.0) -> bool:
    """If local llama-server was auto-started and is currently loading into VRAM, wait until it answers."""
    if _LOCAL_LLM_PROCESS is None or _LOCAL_LLM_PROCESS.poll() is not None:
        return False
    elapsed = time.monotonic() - _LOCAL_LLM_STARTED_AT
    if elapsed > 45.0:
        return False
    base = (LLM_CONFIG.get("local_llm_url") or "http://127.0.0.1:1234/v1").rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    deadline = time.monotonic() + max(1.0, min(timeout, 45.0 - elapsed))
    while time.monotonic() < deadline:
        if _LOCAL_LLM_PROCESS.poll() is not None:
            return False
        try:
            with urlopen_local(f"{base}/models", timeout=1.0) as response:
                response.read()
            return True
        except Exception:
            time.sleep(0.4)
    return False


def report_provider_status():
    """One startup line naming the active provider. For a local server it also checks,
    without generating anything, that the server answers."""
    provider = LLM_CONFIG.get("provider", "local")
    if provider != "local":
        print(f"[AI CORE HUB] Provider: {provider} (cloud).")
        console.feed(f"Model: {provider} (cloud).", log=False)
        return
    base = (LLM_CONFIG.get("local_llm_url") or "").rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    model = LLM_CONFIG.get("local_llm_model")
    try:
        with urlopen_local(f"{base}/models", timeout=2.0) as response:
            response.read()
        print(f"[AI CORE HUB] Provider: local model '{model}' at {base} (reachable).")
        console.feed(f"Model ready: {model} on this PC.", log=False)
    except Exception as exc:
        if _LOCAL_LLM_PROCESS is not None and _LOCAL_LLM_PROCESS.poll() is None:
            def _bg_wait_ready():
                if wait_for_autostarted_local_llm(timeout=30.0):
                    print(f"[AI CORE HUB] Provider: local model '{model}' at {base} (reachable).")
                    console.feed(f"Model ready: {model} on this PC.", log=False)
                else:
                    print(f"[AI CORE WARNING] Provider: auto-started local model '{model}' at {base} did not become ready in time.")
                    console.feed(f"Local model {model} failed to start; check local_llm_server.log.", "warn", log=False)
            threading.Thread(target=_bg_wait_ready, name="Local-LLM-Wait", daemon=True).start()
            return
        print(f"[AI CORE WARNING] Provider: local model '{model}' at {base} is NOT reachable ({exc}). "
              "Start the local server, or set API_PROVIDER=gemini in .env for cloud.")


def startup_model_check(api_key, model_name, fallback_model):
    """Run the optional provider smoke test without blocking game IPC."""
    print("[AI CORE HUB] Verifying AI model connection in background...")
    try:
        import random
        sample_line, sys_instruct, sample_npc, sample_race, sample_gender = random.choice(LORE.VOICE_WARMUP)
        sample_reply = call_gemini_api(
            api_key,
            model_name,
            sys_instruct,
            [{"role": "user", "text": sample_line}],
            max_tokens=60,
            fallback_model=fallback_model,
        )
        if sample_reply:
            sample_reply_text = sample_reply.strip()
            print(f"[AI CORE TEST] Player: \"{sample_line}\"")
            print(f"[AI CORE TEST] {sample_npc}: \"{sample_reply_text}\"")
            try:
                if sentient_voice and hasattr(sentient_voice, "VOICE_CONFIG") and sentient_voice.VOICE_CONFIG.get("enabled"):
                    sentient_voice.generate_npc_voice(sample_reply_text, npc_name=sample_npc, race=sample_race, gender=sample_gender)
            except Exception:
                pass
        else:
            print("[AI CORE WARNING] Background sample generation returned an empty response. Provider readiness will be checked per request.")
    except Exception as sample_err:
        print(f"[AI CORE WARNING] Background sample generation failed: {sample_err}")


def _assert_not_running_under_usvfs() -> None:
    """Fail early when MO2 has injected USVFS into the Python daemon."""
    if os.name != "nt":
        return
    try:
        import ctypes
        get_module_handle = ctypes.windll.kernel32.GetModuleHandleW
        get_module_handle.argtypes = [ctypes.c_wchar_p]
        get_module_handle.restype = ctypes.c_void_p
        if get_module_handle("usvfs_x64.dll"):
            raise RuntimeError(
                "MO2 USVFS is injected into the daemon; add python.exe and "
                "pythonw.exe to the Skyrim executable blacklist and relaunch."
            )
    except AttributeError:
        return


def main():
    global should_shutdown, server_socket
    heard_memory.start(
        get_world_dir,
        (str(v.get("name") or "") for v in prompt_generator.CANONICAL_NPC_LORE.values() if isinstance(v, dict)),
        name_of=lambda npc_id: str((prompt_generator.get_canonical_npc_lore(npc_id) or {}).get("name") or ""),
    )
    threading.Thread(
        target=heard_memory.cleanup_all,
        args=(os.path.dirname(os.path.abspath(get_world_dir("cleanup_probe"))),
              ['~/Documents/My Games/Skyrim/Saves', '%LOCALAPPDATA%/ModOrganizer/Skyrim/profiles']),
        name="MemoryCleanup", daemon=True,
    ).start()
    install_daemon_logging()
    _world_call("world engine start", _world_start)  # world-engine
    _assert_not_running_under_usvfs()
    disable_windows_quickedit()
    print("[AI CORE HUB] Python Daemon starting...")
    verbose = debug_enabled()
    if verbose:
        print("[AI CORE HUB] Verbose logging ON (SENTIENT_DEBUG=1).")
    else:
        print("[AI CORE HUB] Verbose logging off. Set SENTIENT_DEBUG=1 in .env for the banner, per-request IPC trace and provider self-test.")
    emblem = (
        "\n        .--------------------------------------.\n"
        f"        |  {LORE.BANNER_TITLE:^36}  |\n"
        f"        |  {LORE.BANNER_QUOTES[0]:^36}  |\n"
        f"        |  {LORE.BANNER_QUOTES[1]:^36}  |\n"
        "        `--------------------------------------'\n"
    )
    if verbose:
        print(emblem)
    api_key, model_name, fallback_model, lightweight_model = parse_env()
    if not api_key:
        sys.exit(1)
        
    print(f"[AI CORE HUB] Loaded configuration: Primary={model_name}, Lightweight={lightweight_model}")
    
    # Ensure the Sentient config directory exists
    os.makedirs(get_primary_config_dir(), exist_ok=True)

    try:
        pruned_logs = console.prune_oversized_logs()
        if pruned_logs:
            print(f"[AI CORE HEALTH] Pruned oversized logs: {', '.join(pruned_logs)}")
    except Exception as prune_err:
        print(f"[AI CORE HEALTH WARNING] Log cap check skipped: {prune_err}")
    
    print("[AI CORE DIAGNOSTIC] Verifying game environment and mod installation...")
    lua_dir = os.path.join("Data", PROFILE.xse_folder, "Plugins", "Sentient")
    if os.path.exists(lua_dir):
        print(f"[AI CORE DIAGNOSTIC] Sentient data folder verified at: {os.path.abspath(lua_dir)}")
    else:
        print(f"[AI CORE WARNING] Could not find '{lua_dir}'! Make sure main.py is running directly inside your Skyrim game directory.")
        
    omw_script = os.path.join("Data", PROFILE.xse_folder, "Plugins", PROFILE.plugin_dll)
    if os.path.exists(omw_script):
        print(f"[AI CORE DIAGNOSTIC] Native XSE plugin verified: {omw_script}")
    else:
        print(f"[AI CORE WARNING] Missing '{omw_script}' ! Script extender loads it from Data/<XSE>/Plugins to connect the game to the AI.")
    
    # Auto-start local model server (and optional Whisper/XTTS servers) before game IPC starts,
    # so the GPU is already loading the GGUF while the game boots.
    autostart_local_services()

    # Local IPC comes up immediately; external model checks cannot hold the
    # game at "connection refused" while DNS/API calls are slow or offline.
    try:
        start_ipc_services(api_key, model_name)
    except Exception:
        sys.exit(1)
    report_provider_status()

    # The provider self-test spends a real model call, so it only runs in verbose mode.
    if verbose:
        startup_check = threading.Thread(
            target=startup_model_check,
            args=(api_key, model_name, fallback_model),
            name="Provider-Startup-Check",
            daemon=True,
        )
        startup_check.start()
    
    print("[LE BIO] Game-data-only profiles; no background biography model calls.")
    
    try:
        while not should_shutdown:
            time.sleep(0.1)
    except KeyboardInterrupt:
        print("\n[AI CORE HUB] Ctrl+C detected. Shutting down...")
        should_shutdown = True
        _shutdown_ref[0] = True
        
    try:
        server_socket.close()
    except Exception:
        pass
        
    print("[AI CORE HUB] Python Daemon stopped.")

if __name__ == "__main__":
    main()

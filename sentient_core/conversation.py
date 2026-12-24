"""Per-NPC conversation sessions that keep each model request an exact extension of the last.

A local llama.cpp server reuses its work only where a new prompt matches the previous one
token for token. With sliding-window models such as Gemma, that reuse needs the whole
previous request as the start of the new one. So within a conversation the system prompt
stays fixed and each turn appends to the exact messages already sent. Fresh per-turn
lookups travel in the new message instead of the system prompt.

Anything that changes what came before ends the session: a different cell, memory
compression, a line recorded from vanilla dialogue or overheard from another conversation,
or a long pause. The next turn then builds a new system prompt. Changes that don't alter
what came before (items, disposition, who is nearby) travel in the turn message instead;
see sentient_core.dialogue_context.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Hashable, List, Mapping, Optional, Sequence, Set

DEFAULT_TTL_SECONDS = 600.0


def fingerprint(value: Any) -> str:
    """Stable digest of JSON-like data (a history list, an inventory)."""
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(encoded.encode("utf-8")).hexdigest()


def conversation_signature(npc_id: Any, request_data: Mapping[str, Any]) -> str:
    """What must stay the same for a conversation to continue: the NPC and the cell.
    Everything else that changes during a conversation is reported in the turn message."""
    player = request_data.get("player_data") or {}
    cell = player.get("cell") or request_data.get("active_cell") or ""
    return fingerprint([str(npc_id).lower(), cell])


def compose_turn_message(text: str, knowledge_lines: Sequence[str], avoid_words: Sequence[str]) -> str:
    """The user message for a continuing turn: this turn's lookups and repetition guard,
    then the turn's own text. Returns the text unchanged when there is nothing to add."""
    parts = []
    knowledge = "\n".join(knowledge_lines).strip()
    if knowledge:
        parts.append(knowledge)
    if avoid_words:
        parts.append(
            "Do not mention these again; you have repeated them recently: " + ", ".join(avoid_words) + "."
        )
    if not parts:
        return text
    return "[Context for this turn]\n" + "\n\n".join(parts) + "\n\n" + text


@dataclass
class ConversationSession:
    system_prompt: str
    signature: str
    messages: List[Dict[str, Any]] = field(default_factory=list)
    memory_fingerprint: str = ""
    sent_knowledge: Set[str] = field(default_factory=set)
    last_used: float = 0.0
    context: Any = None  # what the conversation has been told so far (a DialogueContext)


class ConversationSessions:
    """Thread-safe store of live conversation sessions, keyed by (world, NPC)."""

    def __init__(self, ttl_seconds: float = DEFAULT_TTL_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self._sessions: Dict[Hashable, ConversationSession] = {}
        self._lock = threading.Lock()
        self._ttl = ttl_seconds
        self._clock = clock

    def resume(self, key: Hashable, signature: str, memory_fingerprint: str) -> Optional[ConversationSession]:
        """Return the session when this turn can extend it exactly; otherwise end it."""
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                return None
            fresh = self._clock() - session.last_used <= self._ttl
            if fresh and session.signature == signature and session.memory_fingerprint == memory_fingerprint:
                return session
            del self._sessions[key]
            return None

    def start(
        self,
        key: Hashable,
        signature: str,
        system_prompt: str,
        knowledge_lines: Sequence[str] = (),
        context: Any = None,
    ) -> ConversationSession:
        """Begin a session; these lookups count as sent in its first turn."""
        session = ConversationSession(
            system_prompt=system_prompt,
            signature=signature,
            sent_knowledge={line for line in knowledge_lines if line.startswith("- ")},
            last_used=self._clock(),
            context=context,
        )
        with self._lock:
            self._sessions[key] = session
        return session

    def take_new_knowledge(self, session: ConversationSession, knowledge_lines: Sequence[str]) -> List[str]:
        """Keep only lookup entries not already sent in this session, with their headings."""
        out: List[str] = []
        heading: Optional[str] = None
        pending: List[str] = []
        for line in list(knowledge_lines) + ["### end"]:
            if line.startswith("### "):
                if heading is not None and pending:
                    out += [heading] + pending + [""]
                heading, pending = line, []
            elif line.startswith("- ") and line not in session.sent_knowledge:
                pending.append(line)
                session.sent_knowledge.add(line)
        return out

    def finish_turn(
        self,
        key: Hashable,
        session: ConversationSession,
        sent_messages: Sequence[Mapping[str, Any]],
        reply: str,
        memory_fingerprint: str,
    ) -> None:
        """Record exactly what this turn sent plus the reply; the next turn extends it."""
        with self._lock:
            session.messages = [dict(message) for message in sent_messages] + [{"role": "model", "text": reply}]
            session.memory_fingerprint = memory_fingerprint
            session.last_used = self._clock()
            self._sessions[key] = session

    def clear(self, world_id: Optional[str] = None) -> int:
        """Invalidate cached conversation sessions (all, or for one world) on save/load."""
        with self._lock:
            if world_id is None:
                count = len(self._sessions)
                self._sessions.clear()
                return count
            keys = [k for k in self._sessions if isinstance(k, tuple) and k and k[0] == world_id]
            for k in keys:
                del self._sessions[k]
            return len(keys)


# Protocol labels may be localized names or instance IDs. Never guess a cast member.
_SPEAKER_LINE_RE = re.compile(r"^\s*(?:[-*]\s*)?(?:\[([^\]]+)\]|([\w][\w'’ .()#-]{0,127}))\s*:\s*(.+)$")
_INLINE_SPEAKER_BOUNDARY_RE = re.compile(r"""([.!?]["')\]]*)[ \t]+(?=\[[^\]\r\n]+\]\s*:|[\w][\w'’ .()#-]{0,127}\s*:)""")


def _speaker_key(value: Any) -> str:
    import unicodedata
    return " ".join(unicodedata.normalize("NFC", str(value or "")).casefold().split())


def _speaker_base(value: Any) -> str:
    return _speaker_key(re.sub(r"\s*\([^)]*\)\s*$", "", str(value or "")))


def resolve_roster_speaker(label: Any, participants: Sequence[Mapping[str, Any]]) -> Optional[Mapping[str, Any]]:
    """Prefer exact IDs, then exact supplied labels/names, then unique role-stripped names.
    Ambiguity at a stronger tier must not fall through to weaker matching.
    """
    key = _speaker_key(label)
    if not key:
        return None
    roster = [p for p in participants if isinstance(p, Mapping)
              and _speaker_key(p.get("id")) not in ("", "player")]

    def unique(rows):
        identities = {_speaker_key(p.get("id")) for p in rows}
        return rows[0] if len(identities) == 1 else None

    exact_id = [p for p in roster if key == _speaker_key(p.get("id"))]
    if exact_id:
        return unique(exact_id)
    exact_label = [p for p in roster if key in (_speaker_key(p.get("name")), _speaker_key(p.get("label")))]
    if exact_label:
        return unique(exact_label)
    base = _speaker_base(key)
    equivalent = [p for p in roster if base and base == _speaker_base(p.get("name"))]
    return unique(equivalent) if equivalent else None


def parse_multi_speaker_lines(
    reply: str,
    participants: Sequence[Mapping[str, Any]],
    *,
    unlabelled_speaker_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """A single actor or verified director-selected actor can speak without a label.
    Explicit unknown, ambiguous or unexpectedly reassigned actors cannot.
    """
    roster = [p for p in participants if isinstance(p, Mapping)
              and _speaker_key(p.get("id")) not in ("", "player")]
    if not roster:
        return []
    allowed_plain = (resolve_roster_speaker(unlabelled_speaker_id, roster)
                     if unlabelled_speaker_id else
                     roster[0] if len({_speaker_key(p["id"]) for p in roster}) == 1 else None)
    if unlabelled_speaker_id and allowed_plain is None:
        print("[NPC ROSTER] rejected invalid director speaker")
        return []
    expected = allowed_plain if unlabelled_speaker_id else None
    parsed: List[Dict[str, Any]] = []
    dialogue = _INLINE_SPEAKER_BOUNDARY_RE.sub(r"\1\n", str(reply or ""))
    for raw_line in dialogue.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _SPEAKER_LINE_RE.match(line)
        if match:
            label = (match.group(1) or match.group(2) or "").strip()
            speaker = resolve_roster_speaker(label, roster)
            if speaker is None or (expected is not None and _speaker_key(speaker["id"]) != _speaker_key(expected["id"])):
                print(f"[NPC ROSTER] rejected unknown, ambiguous or unexpected speaker: {label!r}")
                continue
            spoken = match.group(3).strip()
            while True:
                duplicate = _SPEAKER_LINE_RE.match(spoken)
                if not duplicate:
                    break
                dlabel = (duplicate.group(1) or duplicate.group(2) or "").strip()
                dspeaker = resolve_roster_speaker(dlabel, roster)
                if dspeaker is None or _speaker_key(dspeaker["id"]) != _speaker_key(speaker["id"]):
                    break
                spoken = duplicate.group(3).strip()
        else:
            speaker = allowed_plain
            if speaker is None:
                print("[NPC ROSTER] rejected unlabelled group line")
                continue
            spoken = line.lstrip("-* ").strip()
        spoken = spoken.strip('"').strip()
        if spoken:
            parsed.append({
                "speaker": str(speaker.get("name") or speaker["id"]),
                "speaker_id": str(speaker["id"]),
                "race": str(speaker.get("race") or ""),
                "gender": str(speaker.get("gender") or ""),
                "text": spoken,
            })
    return parsed

"""Pure, deterministic NPC action/item tag processing and regional cell rumors.

Replaces the legacy ``addon_manager.py`` immersion-addon
runtime hook registry without injecting prompt-bloating boilerplate into the
KV-cached system prompt.
"""
from __future__ import annotations

import re
from typing import Any

from game_lore import LORE
from sentient_game_profile import PROFILE

from .model_stream import parse_engine_action_tags


# --- LOCALIZED RUMORS ---
CELL_RUMORS: dict[str, list[str]] = LORE.CELL_RUMORS


def _load_protected_items() -> set[str]:
    """Editor IDs and form IDs of this game's keys, quest items and unique artifacts (from sentient_data)."""
    import json
    from pathlib import Path

    protected: set[str] = set()
    for base in (Path(__file__).resolve().parent.parent / "sentient_data", Path.cwd() / "sentient_data"):
        path = base / "esm_quest_items.json"
        if path.is_file():
            try:
                for entry in json.loads(path.read_text(encoding="utf-8")):
                    protected.add(str(entry.get("edid", "")).lower())
                    protected.add(str(entry.get("formid", "")).lower())
            except (OSError, ValueError):
                pass
            break
    protected.discard("")
    return protected


QUEST_ITEM_BLACKLIST: set[str] = set(LORE.QUEST_ITEM_BLACKLIST) | _load_protected_items()


_GIVE_TAG_PATTERN = r"GIVE_ITEM|GIVE|OFFER_ITEM"
_REQUEST_TAG_PATTERN = r"REQUEST_ITEM|REQUEST|TAKE_ITEM|DEMAND_ITEM"
_GIVE_TAG_RE = re.compile(r"\[\s*(?:" + _GIVE_TAG_PATTERN + r")\s*:\s*[^\]]*\]", re.IGNORECASE)
_REQUEST_TAG_RE = re.compile(r"\[\s*(?:" + _REQUEST_TAG_PATTERN + r")\s*:\s*[^\]]*\]", re.IGNORECASE)


def is_protected_quest_item(item_id: str) -> bool:
    """Return True if *item_id* is a protected main-quest item or major artifact."""
    if not item_id:
        return False
    item_lower = str(item_id).lower().strip()
    if item_lower in QUEST_ITEM_BLACKLIST:
        return True
    # Pattern-based protections for this game's main/side quest editor-ID prefixes
    if item_lower.startswith(LORE.QUEST_ITEM_PREFIXES):
        return True
    return False


def _normalize_item_id(item_id: str) -> str:
    clean = str(item_id).strip().strip("\"'").lower()
    if clean in LORE.CURRENCY_ALIASES:
        return PROFILE.currency_edid
    return clean


def _parse_item_tags(tag_pattern: str, reply_text: str) -> list[tuple[str, int]]:
    """Parse ``[TAG: count item]``, ``[TAG: item, count]``, or ``[TAG: item]`` tags."""
    items: list[tuple[str, int]] = []
    raw_matches = re.findall(
        r"\[\s*(?:" + tag_pattern + r")\s*:\s*([^\]]*?)\s*\]",
        reply_text,
        re.IGNORECASE,
    )
    for raw_arg in raw_matches:
        arg = raw_arg.strip()
        if not arg:
            items.append(("", 0))
            continue
        # Pattern 1: Count first: [TAG: 10 Caps001] or [TAG: 10, Caps001]
        m_count_first = re.match(r"^([+-]?\d+)[\s,:]+(.+)$", arg)
        if m_count_first:
            count = int(m_count_first.group(1))
            item_name = m_count_first.group(2)
        else:
            # Pattern 2: Item first: [TAG: item_id, count] / [TAG: item_id: count] / [TAG: item_id count] / [TAG: item_id]
            m_item_count = re.match(r"^(.+?)(?:\s*[,:]\s*|\s+)([+-]?\d+)$", arg)
            if m_item_count:
                item_name = m_item_count.group(1)
                count = int(m_item_count.group(2))
            else:
                item_name = arg
                count = 1
        norm_id = _normalize_item_id(item_name)
        items.append((norm_id, count))
    return items


def process_npc_action_tags(
    reply_text: str,
    npc_name: str = "",
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract item transfer tags and single-pass engine action tags from *reply_text*.

    Returns ``(cleaned_reply, engine_actions, requested_items, offered_items)``.
    Protected quest items and major artifacts are blocked and logged.
    """
    if not reply_text:
        return "", [], [], []

    cleaned = str(reply_text)
    speaker = npc_name or "NPC"

    offered_items: list[dict[str, Any]] = []
    parsed_give = _parse_item_tags(_GIVE_TAG_PATTERN, cleaned)
    for item_id, count in parsed_give:
        if is_protected_quest_item(item_id):
            print(
                f"[AI CORE SECURITY] Blocked attempt by {speaker} to give "
                f"protected quest item/artifact: {item_id}"
            )
        offered_items.append({"id": item_id, "count": count})
    cleaned = _GIVE_TAG_RE.sub("", cleaned).strip()

    requested_items: list[dict[str, Any]] = []
    parsed_request = _parse_item_tags(_REQUEST_TAG_PATTERN, cleaned)
    for item_id, count in parsed_request:
        if is_protected_quest_item(item_id):
            print(
                f"[AI CORE SECURITY] Blocked attempt by {speaker} to request "
                f"protected quest item/artifact: {item_id}"
            )
        requested_items.append({"id": item_id, "count": count})
    cleaned = _REQUEST_TAG_RE.sub("", cleaned).strip()

    cleaned, engine_actions = parse_engine_action_tags(cleaned)
    if engine_actions:
        print(f"[AI CORE ACTION TAGS] Extracted single-pass engine actions for {speaker}: {engine_actions}")

    return cleaned, engine_actions, requested_items, offered_items


def validate_trade_proposals(requested_items, offered_items, request_data):
    """Validate proposal stock/direction against this turn's runtime payload.

    This is only proposal-time evidence, not a transfer receipt. The native
    executor must still revalidate identities and quantities on acceptance.
    Missing inventory is unknown, never permission to fabricate stock.
    """
    if requested_items and offered_items:
        return [], [], ["mixed transfer directions cannot be represented by the native accept UI"]
    if not requested_items and not offered_items:
        return [], [], []
    direction = "player_data" if requested_items else "target_data"
    source = request_data.get(direction) if isinstance(request_data, dict) else None
    inventory = source.get("inventory") if isinstance(source, dict) else None
    if not isinstance(inventory, list):
        return [], [], [f"{direction} inventory unavailable"]
    proposals = requested_items or offered_items

    def key(v):
        text = str(v or "").strip().casefold()
        raw = _normalize_item_id(text)
        if raw == PROFILE.currency_edid or text == "0x0000000f":
            return "0000000f"
        if re.fullmatch(r"(?:0x)?[0-9a-f]{8}", raw):
            return raw.removeprefix("0x")
        return raw

    stock = {}
    for row in inventory:
        if not isinstance(row, dict):
            continue
        aliases = {key(row.get(field)) for field in ("id", "recordId", "formId")} - {""}
        # Require reported positive integer quantity; never substitute a default.
        count = row.get("count", row.get("quantity"))
        if type(count) is not int or count <= 0:
            continue
        if any(is_protected_quest_item(a) or is_protected_quest_item("0x" + a) for a in aliases):
            continue
        ref = str(row.get("formId") or "").strip().lower().removeprefix("0x")
        if not re.fullmatch(r"[0-9a-f]{8}", ref) or ref == "00000000":
            continue
        if is_protected_quest_item(ref) or is_protected_quest_item("0x" + ref):
            continue
        for alias in aliases | {ref}:
            stock.setdefault(alias, []).append((ref, count, str(row.get("name") or "").strip()))

    validated, used = [], set()
    for item in proposals:
        if not isinstance(item, dict):
            return [], [], ["malformed item proposal"]
        raw = str(item.get("id") or "").strip()
        count = item.get("count")
        identity = key(raw)
        if not identity or type(count) is not int or not 0 < count <= 100000:
            return [], [], ["invalid item identity or count"]
        matches = stock.get(identity, [])
        if len(matches) != 1 or matches[0][0] in used or matches[0][1] < count:
            return [], [], [f"{direction}: insufficient, absent, duplicate, or ambiguous stock for {identity}"]
        if is_protected_quest_item(identity):
            return [], [], [f"protected item {identity}"]
        used.add(matches[0][0])
        validated.append({"id": matches[0][0], "count": count,
                          "name": matches[0][2] or matches[0][0]})
    return (validated, [], []) if requested_items else ([], validated, [])


SERVICE_ACTIONS: tuple[str, ...] = tuple(LORE.SERVICE_ACTIONS)
SKILL_AVS: dict[str, str] = dict(LORE.SKILL_AVS)

# Services a speaker may perform with a tag (Morrowind parity). Only what this game's plugin can
# actually do is kept; the rest is dropped with a logged reason so the game never claims a fake heal.
_HEALER_HINTS = ("healer", "priest", "priestess", "doctor", "medic", "physician", "apothecary", "alchemist",
                 "temple", "church", "chaplain", "monk", "surgeon", "nurse")
_LAW_HINTS = ("guard", "sheriff", "security", "captain", "jarl", "steward", "legion", "watch", "magistrate",
              "thieves guild")


def _speaker_traits(speaker: dict[str, Any] | None) -> str:
    if not isinstance(speaker, dict):
        return ""
    parts: list[Any] = [speaker.get("class"), speaker.get("name"), speaker.get("race")]
    for fac in speaker.get("factions") or []:
        parts.append(fac.get("name") if isinstance(fac, dict) else fac)
    return " ".join(str(p or "") for p in parts).lower()


def resolve_skill(name: Any) -> str | None:
    """Map a spoken skill name to this game's actor-value name (verified against the game exe)."""
    key = " ".join(str(name or "").replace("_", " ").split()).lower().strip(" .!'\"")
    if not key:
        return None
    if key in SKILL_AVS:
        return SKILL_AVS[key]
    flat = key.replace(" ", "").replace("-", "")
    for alias, av in SKILL_AVS.items():
        if alias.replace(" ", "").replace("-", "") == flat or av.lower() == flat:
            return av
    return None


def validate_engine_actions(
    actions: list[dict[str, Any]],
    speaker: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Drop service actions this game cannot perform or this speaker cannot honestly offer.

    Returns ``(kept_actions, reasons_for_dropped)``.
    """
    kept: list[dict[str, Any]] = []
    dropped: list[str] = []
    traits = _speaker_traits(speaker)
    for act in actions or []:
        if not isinstance(act, dict):
            continue
        kind = str(act.get("action") or "").lower()
        if kind in ("heal", "pardon", "train_skill"):
            if kind not in SERVICE_ACTIONS:
                dropped.append(f"{kind}: not part of this game")
                continue
            if kind == "heal" and speaker is not None and traits and not any(h in traits for h in _HEALER_HINTS):
                dropped.append("heal: the speaker is not a healer")
                continue
            if kind == "pardon" and speaker is not None and not any(h in traits for h in _LAW_HINTS):
                dropped.append("pardon: only the law can clear a bounty")
                continue
            if kind == "train_skill":
                av = resolve_skill(act.get("skill"))
                if not av:
                    dropped.append(f"train_skill: no skill '{act.get('skill')}' in this game")
                    continue
                act = dict(act, skill_av=av)
        kept.append(dict(act))
    return kept, dropped

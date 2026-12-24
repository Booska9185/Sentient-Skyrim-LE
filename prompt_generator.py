from game_lore import LORE
from sentient_game_profile import PROFILE

_VITAL_LABELS = (
    ("health", "Health"),
    ("magicka", "Magicka"),
    ("stamina", "Stamina"),
    ("action_points", "Action Points"),
    ("radiation", "Radiation"),
)


def _vital_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return int(round(number)) if abs(number - round(number)) < 0.05 else round(number, 1)


def format_vitals(data) -> str:
    """Format only the vitals the game actually reported."""
    parts = []
    for key, label in _VITAL_LABELS:
        stat = data.get(key) if isinstance(data, dict) else None
        if isinstance(stat, dict):
            current = _vital_number(stat.get("current", stat.get("value")))
            if current is None:
                continue
            base = _vital_number(stat.get("base", stat.get("max")))
            parts.append(f"{label} {current}/{base}" if base else f"{label} {current}")
        elif isinstance(stat, (int, float)) and not isinstance(stat, bool):
            num = _vital_number(stat)
            if num is not None:
                parts.append(f"{label} {num}")
    return " | ".join(parts) if parts else "Not reported"
import os
import json


def get_prompt_identity_context() -> str:
    """Return the authoritative setting seam shared by generic Creation prompts."""
    return (
        f"AUTHORITATIVE SETTING IDENTITY: {PROFILE.prompt_game_name} in {PROFILE.prompt_realm}; "
        f"era: {PROFILE.prompt_era}. Voice: {PROFILE.prompt_voice}. "
        "Use only this game's lore and terminology. Do not import another game's factions, "
        "places, creatures, currency, or history."
    )


def _profile_prompt_text(text: str) -> str:
    """Rewrite old Fallout 3 wording that may survive in saved state or custom configs.

    The defaults are already written for the active game (game_lore); this only repairs legacy text,
    whole phrases only, so ordinary words are never touched."""
    rendered = str(text)
    for pattern, new in LORE.LEGACY_TEXT_FIXES:
        rendered = pattern.sub(new, rendered)
    return rendered


def _profile_prompt_value(value):
    """Render only prompt defaults/config values through the identity seam."""
    if isinstance(value, str):
        return _profile_prompt_text(value)
    if isinstance(value, list):
        return [_profile_prompt_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _profile_prompt_value(item) for key, item in value.items()}
    return value


def _profile_prompt_result(text: str) -> str:
    """Attach setting identity to a completed generic prompt."""
    return f"{get_prompt_identity_context()}\n\n{_profile_prompt_text(text)}"


CANONICAL_NPC_LORE = LORE.CANONICAL_NPC_LORE


def _load_esm_npc_canon() -> None:
    """Merge this game's extracted master/DLC NPC canon (sentient_data) underneath hand-crafted entries."""
    canon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sentient_data", "esm_npc_canon.json")
    if not os.path.isfile(canon_path):
        return
    try:
        with open(canon_path, "r", encoding="utf-8") as f:
            esm_canon = json.load(f)
        if not isinstance(esm_canon, dict):
            return
        # Extracted canon is keyed three ways per NPC (editor ID, display name, form ID); hand-crafted lore is keyed
        # by display name, so it is matched by name and laid over every key of that NPC.
        hand_by_name = {str(v.get("name", "")).strip().lower(): v for v in CANONICAL_NPC_LORE.values() if isinstance(v, dict)}
        for key, entry in esm_canon.items():
            if not isinstance(entry, dict):
                continue
            k = str(key).strip().lower()
            hand = CANONICAL_NPC_LORE.get(k) or hand_by_name.get(str(entry.get("name", "")).strip().lower())
            if hand is None:
                CANONICAL_NPC_LORE[k] = entry
            else:
                # Keep hand-crafted fields primary while backfilling extracted canon_facts/services
                merged = dict(entry)
                merged.update(hand)
                CANONICAL_NPC_LORE[k] = merged
    except Exception:
        pass


_load_esm_npc_canon()


def get_canonical_npc_lore(npc_id: str, npc_name: str = "") -> dict | None:
    """Look up canonical NPC lore by ID, base ID (stripping instance digits), or display name."""
    for candidate in (npc_id, npc_name):
        key = str(candidate or "").strip().lower()
        if not key:
            continue
        if key in CANONICAL_NPC_LORE:
            return CANONICAL_NPC_LORE[key]
        # Strip trailing clone/instance digits (e.g., 'fargoth00000000' -> 'fargoth')
        base = key.rstrip("0123456789").rstrip("_")
        if base and base in CANONICAL_NPC_LORE:
            return CANONICAL_NPC_LORE[base]
    return None

DEFAULT_NPC_INSTRUCTIONS = LORE.DEFAULT_NPC_INSTRUCTIONS

DEFAULT_CREATURE_INSTRUCTIONS = LORE.DEFAULT_CREATURE_INSTRUCTIONS

DEFAULT_NARRATOR_INSTRUCTIONS = LORE.DEFAULT_NARRATOR_INSTRUCTIONS

DEFAULT_LORE = LORE.DEFAULT_LORE

DEFAULT_CAMPAIGN_RULES = LORE.DEFAULT_CAMPAIGN_RULES

DEFAULT_MOD_INSTRUCTIONS = LORE.DEFAULT_MOD_INSTRUCTIONS


# Keep the shared default structures intact while routing their generic identity
# labels through the active Creation profile. Canonical NPC data above remains
# intentionally untouched and is not a generic prompt default.


def get_primary_config_dir():
    clean = os.path.join("Data", PROFILE.xse_folder, "Plugins", "Sentient", "config")
    if os.path.exists(clean):
        return clean
    legacy = os.path.join("Data", PROFILE.xse_folder, "Plugins", "Sentient")
    if os.path.exists(legacy):
        return legacy
    return clean

def get_world_dir(world_id):
    legacy = os.path.join("Data", PROFILE.xse_folder, "Plugins", "Sentient", world_id)
    if os.path.exists(legacy):
        return legacy
    return os.path.join("Data", PROFILE.xse_folder, "Plugins", "Sentient", "worlds", world_id)

def load_customization_files(config_dir=None):
    """
    Loads customization JSON files from the config directory. 
    If a file does not exist, it creates it with vanilla-friendly defaults.
    """
    if config_dir is None:
        config_dir = get_primary_config_dir()
    os.makedirs(config_dir, exist_ok=True)
    files = {
        "npc": ("custom_npc_instructions.json", DEFAULT_NPC_INSTRUCTIONS),
        "creature": ("custom_creature_instructions.json", DEFAULT_CREATURE_INSTRUCTIONS),
        "narrator": ("custom_narrator_instructions.json", DEFAULT_NARRATOR_INSTRUCTIONS),
        "lore": ("custom_lore.json", DEFAULT_LORE),
        "rules": ("custom_campaign_rules.json", DEFAULT_CAMPAIGN_RULES),
        "mod": ("custom_mod_instructions.json", DEFAULT_MOD_INSTRUCTIONS)
    }
    
    loaded_data = {}
    legacy_dir = os.path.join("Data", PROFILE.xse_folder, "Plugins", "Sentient")
    for key, (filename, default_val) in files.items():
        path = os.path.join(config_dir, filename)
        
        # Load the file if it exists, check legacy dir as secondary, otherwise fall back to defaults
        target_path = None
        if os.path.exists(path):
            target_path = path
        elif os.path.exists(os.path.join(legacy_dir, filename)):
            target_path = os.path.join(legacy_dir, filename)

        if target_path:
            try:
                with open(target_path, 'r', encoding='utf-8') as f:
                    loaded_data[key] = json.load(f)
            except Exception as e:
                print(f"[AI PROMPT ERROR] Failed to read {filename}, falling back to defaults: {e}")
                loaded_data[key] = default_val
        else:
            loaded_data[key] = default_val
            
    return loaded_data


def write_prompt_logic_info(world_id, system_instruction, history, prompt):
    """Write prompt diagnostics to `prompt_logic_info.json` ONLY when `SENTIENT_DEBUG` is enabled."""
    try:
        from sentient_core.settings import debug_enabled
        if not debug_enabled():
            return
    except Exception:
        return

    world_dir = get_world_dir(world_id)
    os.makedirs(world_dir, exist_ok=True)
    path = os.path.join(world_dir, "prompt_logic_info.json")
    
    # Serialize history
    history_serialized = []
    if history:
        for turn in history:
            history_serialized.append({
                "role": turn.get("role"),
                "text": turn.get("text")
            })
            
    data = {
        "system_instruction": system_instruction,
        "history": history_serialized,
        "prompt": prompt
    }
    
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=True)
    except Exception as e:
        print(f"[AI PROMPT ERROR] Failed to write prompt_logic_info.json: {e}")

def get_dynamic_dm_prompt(world_id, dm_state, player_status, configs):
    title = _profile_prompt_text(dm_state.get("archetype") or PROFILE.chronicler_title)
    mood = dm_state.get("mood", "Immersive")
    notes = dm_state.get("notes", "")
    p_name, p_race, p_gender, p_class, p_factions = player_status

    archetypes = LORE.DM_ARCHETYPES

    base_desc = archetypes.get(title, "A dynamic storyteller.")
    full_desc = f"{base_desc} Current Mood: {mood}. Evolving DM Notes: {notes} (incorporate these notes into your narrative style and observations)."
    
    narrator_cfg = configs.get("narrator", {})
    narrator_rules = narrator_cfg.get("rules", "")
    campaign_cfg = configs.get("rules", {})
    humor = campaign_cfg.get("humor_profile", "")

    prompt_lines = [
        f"You are the Narrator of this chronicle, adopting the persona of **{title}**.",
        f"Persona Guidelines: {full_desc}",
        f"Description Guidelines: {narrator_cfg.get('narrator_persona', '')}",
        f"Rules: {narrator_rules}",
        f"Humor: {humor}",
        f"- Always refer to the player ONLY by their character name: '{p_name}'. NEVER say {LORE.NARRATOR_NEVER_SAY}.",
        "- Focus on immediate, funny observations: what they are doing, where they are, what they are wearing, and what absurd thing is happening nearby.",
        "- Do NOT write silly puns. Keep your character's voice consistent throughout the entire narration.",
        f"- ROLEPLAY CREATIVITY & GROUNDEDNESS: You CAN invent creative tasks, rumors, or roleplay opportunities, but they must be realistic, grounded in {LORE.LORE_WORD}, and fit the player's location and context. No lore-breaking hallucinations.",
        f"- QUEST ITEM OBSESSION FILTER: Do not obsess over, constantly comment on, or repeatedly list quest items in the player's possession (such as {LORE.NARRATOR_QUEST_ITEMS}) unless they are directly relevant to the current quest action.",
        "- STRICT EQUIPMENT GROUNDING: You must ONLY refer to the player's equipped gear exactly as listed in the 'equipped_gear' list. Do not invent or misrepresent their gear.",
        "- STRICT SPATIAL LORE & OBJECT ACCURACY: Do NOT invent nearby physical objects, structures, or furniture unless those objects are explicitly listed in the 'nearby_entities' or 'Scene & Player Context'.",
        "- STRICT NO HALLUCINATION RULE: You must ONLY refer to characters, creatures, or containers that are actually present in the 'Surrounding Cell Contents' or 'Scene & Player Context' lists.",
        "- SELF-CORRECTION AUDIT: Before generating your final response, perform a silent mental audit. Verify that every NPC name, creature, container, or location you mentioned is explicitly listed. If you catch yourself inventing non-existent shopkeepers, guards, doors, or items, rewrite the response to exclude them."
    ]
    prompt_lines.insert(0, get_prompt_identity_context())
    return _profile_prompt_text("\n".join(prompt_lines)), title

def build_auto_narration_prompt(dm_prompt, custom_sys_prompt, quest_log, env_context, action_log, db_ref_entries, custom_lore_entries, configs):
    sys_prompt = [get_prompt_identity_context(), _profile_prompt_text(dm_prompt)]
    
    # ANTI-HALLUCINATION GUARD
    sys_prompt.append("- STRICT NO HALLUCINATION RULE: You must ONLY refer to characters, creatures, or guards that are actually present in the 'Surrounding Cell Contents' or 'Scene & Player Context' lists. Do NOT invent, mention, or imply the presence of any other characters, guards, or bystanders in the immediate scene.")
    
    configs = ensure_configs(configs)
    if custom_sys_prompt:
        sys_prompt.append(f"### Custom Mod Instructions\n{custom_sys_prompt}\n")
    else:
        npc_instructions = configs.get("npc", {}).get("dialogue_guidelines", "")
        if npc_instructions:
            sys_prompt.append(f"### Custom Mod Instructions\n{npc_instructions}\n")
            
    mod_cfg = configs.get("mod", {})
    if mod_cfg.get("custom_directions"):
        sys_prompt.append("### Custom Mod Directions")
        for direction in mod_cfg["custom_directions"]:
            sys_prompt.append(direction)
        sys_prompt.append("")
        
    sys_prompt.append("### Player's Open-Ended Quest Journal")
    has_journal = False
    if quest_log.get("short_term"):
        for entry in quest_log["short_term"]:
            if entry.startswith("Journal:"):
                sys_prompt.append(f"- {entry[8:].strip()}")
                has_journal = True
    if quest_log.get("intermediate_chunks"):
        for chunk in quest_log["intermediate_chunks"]:
            sys_prompt.append(f"- {chunk}")
            has_journal = True
    if not has_journal:
        sys_prompt.append("- None")
        
    if quest_log.get("long_term_summary"):
        sys_prompt.append(f"\n### Quest Journal Chronicle History\n{quest_log['long_term_summary']}\n")
        
    if env_context:
        sys_prompt.append(f"### Scene & Player Context\n{env_context}\n")
        
    if action_log.get("long_term_summary"):
        sys_prompt.append(f"### Player's Actions & History in this World\n{action_log['long_term_summary']}\n")
        
    if action_log.get("intermediate_chunks"):
        sys_prompt.append("### Player's Mid-Term Action History")
        for chunk in action_log["intermediate_chunks"]:
            sys_prompt.append(f"- {chunk}")
        sys_prompt.append("")
        
    # Search game database and custom lore for scribe context
    if db_ref_entries or custom_lore_entries:
        sys_prompt.append("### Campaign & World Lore Context")
        lore_cfg = configs.get("lore", {})
        sys_prompt.append(f"#### General Lore:\n{lore_cfg.get('general_lore', '')}\n")
        if db_ref_entries:
            sys_prompt.append("#### Known Game Database Entities in Area:")
            for entry in db_ref_entries:
                sys_prompt.append(f"- {entry}")
        if custom_lore_entries:
            sys_prompt.append("#### Custom Campaign & World Lore Details:")
            for entry in custom_lore_entries:
                sys_prompt.append(f"- {entry}")
        sys_prompt.append("")
        
    return _profile_prompt_text("\n".join(sys_prompt))

def ensure_configs(configs):
    if configs is None:
        return load_customization_files()
    return configs


def build_quest_compression_prompt(journal_entries, configs=None):
    configs = ensure_configs(configs)
    campaign_cfg = configs.get("rules", {})
    tpl = _profile_prompt_text(campaign_cfg.get("system_templates", {}).get("quest_compression", DEFAULT_CAMPAIGN_RULES["system_templates"]["quest_compression"]))
    
    entries_str = "\n".join([f"- {entry[8:].strip()}" for entry in journal_entries])
    return _profile_prompt_result(tpl.format(journal_entries=entries_str))

def build_mega_quest_compression_prompt(long_term_summary, intermediate_chunks, configs=None):
    configs = ensure_configs(configs)
    campaign_cfg = configs.get("rules", {})
    tpl = _profile_prompt_text(campaign_cfg.get("system_templates", {}).get("mega_quest_compression", DEFAULT_CAMPAIGN_RULES["system_templates"]["mega_quest_compression"]))
    
    chunks_str = "\n".join([f"- {chunk}" for chunk in intermediate_chunks])
    return _profile_prompt_result(tpl.format(long_term_summary=long_term_summary, intermediate_chunks=chunks_str))


def build_unified_action_compression_prompt(p_name, p_race, p_gender, p_class, p_factions, env_context, short_term_actions, dm_title, current_dm_state, quest_log_long_term, quest_log_intermediate, narrator_long_term, narrator_intermediate):
    actions_str = "\n".join([f"- {action}" for action in short_term_actions])
    quest_inter_str = "\n".join([f"- {c}" for c in quest_log_intermediate]) if quest_log_intermediate else "None"
    narrator_inter_str = "\n".join([f"- {c}" for c in narrator_intermediate]) if narrator_intermediate else "None"

    return _profile_prompt_text(f"""{get_prompt_identity_context()}

You are the master DM engine and campaign record-keeper for a {PROFILE.prompt_game_name} AI playthrough.
Analyze the following recent sequence of player actions and current campaign state:

PLAYER: {p_name} ({p_race} {p_gender} {p_class})
FACTIONS: {p_factions}
CURRENT LOCATION & ENVIRONMENT:
{env_context}

DM ARCHETYPE: {dm_title}
CURRENT DM MOOD: {current_dm_state.get('mood', 'Neutral')}
CURRENT DM NOTES: {current_dm_state.get('notes', 'None')}

QUEST LOG HISTORY:
Long term: {quest_log_long_term or 'None'}
Recent quest milestones: {quest_inter_str}

NARRATOR / DM INTERNAL CHRONICLE HISTORY:
Long term: {narrator_long_term or 'None'}
Recent campaign thoughts: {narrator_inter_str}

RECENT RAW PLAYER ACTIONS TO COMPRESS ({len(short_term_actions)} actions):
{actions_str}

TASKS:
Synthesize all of the above and output a single JSON object with the following fields:
1. "chunk_summary": A concise narrative summary of the recent raw player actions. Focus on key story beats, combat outcome, dialogue, items found, location changes, and faction shifts.
2. "dm_archetype": (Updated DM title/archetype based on player behavior, e.g. "{PROFILE.chronicler_title}").
3. "dm_mood": (Updated DM mood/tone, e.g., "Tense", "Mysterious", "Grim", "Humorous").
4. "dm_notes": (Short campaign notes/observations about the player's recent choices).
5. "journal_entry": (A concise, 1-2 sentence quest journal update summarizing major quest progress or new objectives, or "" if none).
6. "dm_thought": (A brief 1-2 sentence internal reflection from the DM about the campaign's direction).
7. "organic_quest": null unless the recent actions create a grounded, optional
   narrative pressure. If present, return an object with: quest_id, title,
   description, giver_npc_id, faction_id, motivation, known_facts,
   unknown_facts, stakes, location, possible_outcomes, player_involvement,
   memory_consequences. Do not invent a quest merely to fill the field.

Return ONLY valid JSON matching this exact structure:
```json
{{
  "chunk_summary": "...",
  "dm_archetype": "...",
  "dm_mood": "...",
  "dm_notes": "...",
  "journal_entry": "...",
  "dm_thought": "...",
  "organic_quest": null
}}
    ```""")


def build_mega_action_compression_prompt(p_name, p_race, p_gender, p_class, p_factions, long_term_summary, intermediate_chunks, configs=None):
    configs = ensure_configs(configs)
    campaign_cfg = configs.get("rules", {})
    tpl = _profile_prompt_text(campaign_cfg.get("system_templates", {}).get("mega_action_compression", DEFAULT_CAMPAIGN_RULES["system_templates"]["mega_action_compression"]))
    
    chunks_str = "\n".join([f"- {chunk}" for chunk in intermediate_chunks])
    return _profile_prompt_result(tpl.format(
        p_name=p_name,
        p_race=p_race,
        p_gender=p_gender,
        p_class=p_class,
        p_factions=p_factions,
        long_term_summary=long_term_summary or "None",
        intermediate_chunks=chunks_str
    ))

def build_short_term_compression_prompt(entity_id, is_narrator, short_term_msgs, configs=None):
    configs = ensure_configs(configs)
    
    if is_narrator:
        narrator_cfg = configs.get("narrator", {})
        tpl = _profile_prompt_text(narrator_cfg.get("system_templates", {}).get("short_term_compression_narrator", DEFAULT_NARRATOR_INSTRUCTIONS["system_templates"]["short_term_compression_narrator"]))
        msgs_str = "\n".join([f"- {msg.get('text', '')}" for msg in short_term_msgs])
        return _profile_prompt_result(tpl.format(messages=msgs_str))
    else:
        campaign_cfg = configs.get("rules", {})
        tpl = _profile_prompt_text(campaign_cfg.get("system_templates", {}).get("short_term_compression_npc", DEFAULT_CAMPAIGN_RULES["system_templates"]["short_term_compression_npc"]))
        
        msgs_lines = []
        for msg in short_term_msgs:
            role_label = "Player: " if msg.get("role") == "user" else f"{entity_id}: "
            msgs_lines.append(f"{role_label}{msg.get('text', '')}")
        msgs_str = "\n".join(msgs_lines)
        return _profile_prompt_result(tpl.format(entity_id=entity_id, messages=msgs_str))

def build_permanent_history_prompt(intermediate_chunks, configs=None):
    configs = ensure_configs(configs)
    campaign_cfg = configs.get("rules", {})
    tpl = _profile_prompt_text(campaign_cfg.get("system_templates", {}).get("permanent_history", DEFAULT_CAMPAIGN_RULES["system_templates"]["permanent_history"]))
    
    chunks_str = "\n".join([f"- {chunk}" for chunk in intermediate_chunks])
    return _profile_prompt_result(tpl.format(intermediate_chunks=chunks_str))

def build_distill_relationship_prompt(entity_id, long_term_summary, intermediate_chunks, configs=None):
    configs = ensure_configs(configs)
    campaign_cfg = configs.get("rules", {})
    tpl = _profile_prompt_text(campaign_cfg.get("system_templates", {}).get("distill_relationship", DEFAULT_CAMPAIGN_RULES["system_templates"]["distill_relationship"]))
    
    chunks_str = "\n".join([f"- {chunk}" for chunk in intermediate_chunks])
    return _profile_prompt_result(tpl.format(entity_id=entity_id, long_term_summary=long_term_summary or "None", intermediate_chunks=chunks_str))

def build_mega_relationship_prompt(entity_id, long_term_summary, intermediate_chunks, configs=None):
    configs = ensure_configs(configs)
    campaign_cfg = configs.get("rules", {})
    tpl = _profile_prompt_text(campaign_cfg.get("system_templates", {}).get("mega_relationship", DEFAULT_CAMPAIGN_RULES["system_templates"]["mega_relationship"]))
    
    chunks_str = "\n".join([f"- {chunk}" for chunk in intermediate_chunks])
    return _profile_prompt_result(tpl.format(entity_id=entity_id, long_term_summary=long_term_summary or "None", intermediate_chunks=chunks_str))


def build_listen_prompt(npc_names, participant_sheets, is_continue, custom_sys_prompt, action_log, quest_log, env_context, db_ref_entries, custom_lore_entries, world_id, configs=None, stealth_context=None, participant_relationships=None):
    configs = ensure_configs(configs)
    campaign_cfg = configs.get("rules", {})
    listen_tpl = _profile_prompt_text(campaign_cfg.get("system_templates", {}).get("listen_to_conversation", DEFAULT_CAMPAIGN_RULES["system_templates"]["listen_to_conversation"]))
    
    participant_info = ""
    stealth_str = f" Stealth State: {stealth_context}." if stealth_context else ""
    if len(npc_names) == 1:
        participant_info = f"The player is observing the following entity:{stealth_str}\n- {npc_names[0]}\n"
        constraints_list = [
            "- DO NOT invent other characters or bystanders. The subject is completely alone.",
            "- The subject should be muttering to themselves, pacing, working, or interacting with their environment.",
            f"- If the subject is a Creature, Robot, or Monster, they MUST use a distinct voice grounded in the active setting: {PROFILE.prompt_creature_voice}. Output ONLY pure spoken words. Do NOT include sound effects in asterisks (no *beep*, *growl*, *buzz*, *hiss*).",
            "- SIGHT & STEALTH AWARENESS: " + (stealth_context or "The subject does not know the player is there. NEVER address or look at the player unless they walk directly into plain sight."),
            f"- STRICT BAN ON PLAYER CHATTER: Do NOT mutter generic phrases about strangers or {PROFILE.stranger_noun}s. Focus on your own chores, sore feet, goods, or troubles.",
            "- Keep dialogue concise (1-2 sentences max).",
            f"- The reply MUST start with '[{npc_names[0]}]: '.",
            "- Adopt a voice, vocabulary, and worldview that matches the character's Race, Gender, Faction, Class, Attributes, Skills, and Inventory. Do not use generic personalities.",
            "- Treat all past events and memories in the context below as ground truth and advance the story naturally. ONLY USE AVAILABLE DATA!"
        ]
        constraints = "\n".join(constraints_list)
    else:
        participant_info = f"The player is listening to the following entities:{stealth_str}\n" + "\n".join([f"- {name}" for name in npc_names]) + "\n"
        constraints_list = [
            "- STRICT NO HALLUCINATION RULE: DO NOT invent new characters, bystanders, or guards. ONLY the specific entities listed above may speak or be present in the scene.",
            "- The listed entities speak in a fluid, organic conversation.",
            f"- STRICT BAN ON UNPROVOKED PLAYER OBSESSION: The speakers MUST NOT open or center their dialogue on generic stranger chatter (e.g. NEVER say 'Did you see that stranger walking around town?' or 'Who is that {PROFILE.stranger_noun}?'). They are conversing with EACH OTHER about their own work, duties and affairs right here, as fits who they are.",
            "- STRICT SPEAKER VARIETY & BAN ON ROUND-TABLE SEQUENCES: You MUST NOT cycle through speakers in sequential order (e.g. NEVER generate A -> B -> C -> A -> B -> C). Break up the order unpredictably! For example, one character can speak twice in a row (e.g. A -> A -> B -> C -> B -> B), or two characters can argue back-and-forth while the third remains silent (e.g. A -> B -> A -> B -> A -> B). Make speaker selection natural, asymmetrical, and surprising.",
            "- REACTION TO RECENT PLAYER DEEDS & CELL EVENTS: If the player just killed local enemies, took keys, spoke to them about freedom, or unlocked/dropped slave bracers, the conversation MUST center on these immediate events! Do NOT speak as if old status-quo conditions still apply when the player just changed them!",
            "- DYNAMIC SIGHT & STEALTH AWARENESS: " + (stealth_context or "The speakers believe they are in complete privacy. They have no idea anyone is listening and speak with complete candor."),
            "- RUMOR DRIFT & GRAPEVINE: When gossiping about local rumors or events, characters naturally speculate, exaggerate, and disagree rather than stating clean encyclopedia facts.",
            "- If a Creature is involved, it can speak and actively converse with the other entities with its distinct monster logic. Output ONLY pure spoken words.",
            "- They must discuss one coherent topic that fits their role and this place, and logically reply to what was just said.",
            "- PLACE & ROLE GROUNDING: The talk MUST fit WHERE they are (the Location below) and WHO they are (the role in brackets after each name, their class and faction). A guard talks about the watch, the gate, the town and trouble on the roads; a merchant about stock and customers; a farmer about crops. Mention ONLY places, people and factions that appear in the context below. Never move the scene somewhere else, never name distant or made-up regions, and never invent shipments, journeys or plots that the context does not support.",
            "- Anyone not listed above (including whoever the player is currently looking at) is NOT in this conversation; do not make them the subject unless the recent events below involve them.",
            "- The scene MUST consist of 4 to 6 short dialogue exchanges in total.",
            "- Each reply MUST start with '[Name]: ' on a new line.",
            "- Keep each spoken sentence concise (under 15 words per sentence) and each reply to 1 to 2 sentences max so subtitles never clip.",
            "- Let their Race, Gender, Faction, Class, Attributes, and Inventory naturally dictate their voice, motives, and worldview.",
            "- Output ONLY the spoken dialogue in the format: '[Name]: [1-2 short sentences of dialogue]'. Do NOT include physical actions, descriptions, sound effects, or parentheticals in asterisks."
        ]
        if participant_relationships:
            constraints_list.append(f"- INTER-NPC RELATIONSHIP MATRIX:\n{participant_relationships}")
        constraints = "\n".join(constraints_list)
        
    custom_mod_instructions = ""
    if custom_sys_prompt:
        custom_mod_instructions = f"### Custom Mod Instructions\n{custom_sys_prompt}\n"
        
    short_term_actions = action_log.get("short_term", [])
    raw_actions_str = "\n".join([f"- {act}" for act in short_term_actions]) if short_term_actions else "None"
    action_log_summary = f"#### Recent Real-Time Actions in Area:\n{raw_actions_str}\n\n#### Prior Campaign Chronicle:\n{action_log.get('long_term_summary', 'None')}"
    
    quest_log_summary_lines = []
    if quest_log.get("short_term") or quest_log.get("intermediate_chunks"):
        if quest_log.get("short_term"):
            for obj in quest_log["short_term"]:
                if obj.startswith("Journal:"):
                    quest_log_summary_lines.append(f"- {obj[8:].strip()}")
        if quest_log.get("intermediate_chunks"):
            for chunk in quest_log["intermediate_chunks"]:
                quest_log_summary_lines.append(f"- {chunk}")
    quest_log_summary = "\n".join(quest_log_summary_lines) if quest_log_summary_lines else "None"
    
    full_env_context = env_context
    if participant_sheets:
        full_env_context += "\n\n## Eavesdropped Characters Stats\n" + "\n".join(participant_sheets)
        
    campaign_lore_context = ""
    if db_ref_entries or custom_lore_entries:
        lore_lines = ["### Campaign & World Lore Context"]
        if db_ref_entries:
            lore_lines.append("#### Known Game Database Entities in Area:")
            for entry in db_ref_entries:
                lore_lines.append(f"- {entry}")
        if custom_lore_entries:
            lore_lines.append("#### Custom Campaign & World Lore Details:")
            for entry in custom_lore_entries:
                lore_lines.append(f"- {entry}")
        campaign_lore_context = "\n".join(lore_lines)
        
    return get_prompt_identity_context() + "\n\n" + _profile_prompt_text(listen_tpl.format(
        participant_info=participant_info,
        constraints=constraints,
        custom_mod_instructions=custom_mod_instructions,
        action_log_summary=action_log_summary,
        quest_log_summary=quest_log_summary,
        env_context=full_env_context,
        campaign_lore_context=campaign_lore_context
    ))

def build_player_spoken_prompt(player_data, player_memory, cell_entities, action_history, quest_log=None, configs=None):
    """
    Constructs the prompt for generating the player character's spoken out loud dialogue.
    Integrates vitals, active cell context, equipment, memory tiers, and quest status.
    Strictly forbids internal thoughts, monologue, or thinking tags.
    """
    name = player_data.get("name", f"Unknown {PROFILE.stranger_noun.title()}")
    race = player_data.get("race", PROFILE.default_race)
    gender = player_data.get("gender", "Male")
    class_name = player_data.get("class", PROFILE.default_class)
    level = player_data.get("level", 1)
    
    health = player_data.get("health", {})
    magicka = player_data.get("magicka", {})
    stamina = player_data.get("stamina", {})
    hp_cur, hp_base = health.get("current", 0), health.get("base", 0)
    mp_cur, mp_base = magicka.get("current", 0), magicka.get("base", 0)
    sp_cur, sp_base = stamina.get("current", 0), stamina.get("base", 0)
    
    bounty = player_data.get("bounty", 0)
    reputation = player_data.get("reputation", 0)
    factions = player_data.get("factions", [])
    # The plugin sends factions as dicts ({"name": ..., "rank": ...}); older data sent plain names.
    faction_names = [str(f.get("name") or f.get("id") or "").strip() if isinstance(f, dict) else str(f).strip()
                     for f in (factions or [])]
    faction_names = [n for n in faction_names if n]
    faction_str = ", ".join(faction_names) if faction_names else "None"
    
    equipped_gear = player_data.get("equipped_gear", [])
    gear_str = ", ".join([g.get("name", str(g)) if isinstance(g, dict) else str(g) for g in equipped_gear]) if equipped_gear else "Nothing equipped"
    
    pers_summary = player_data.get("personality_summary", "")
    pers_goals = player_data.get("long_term_goals", "")

    active_cell = cell_entities.get("active_cell", "Unknown Cell") if isinstance(cell_entities, dict) else str(cell_entities)
    nearby_descs = cell_entities.get("nearby_descriptions", []) if isinstance(cell_entities, dict) else []
    nearby_raw = cell_entities.get("nearby_entities", []) if isinstance(cell_entities, dict) else []

    if nearby_descs:
        surroundings_section = "\n".join(nearby_descs[:8])
    else:
        nearby_items = []
        if nearby_raw:
            for ent in nearby_raw[:20]:
                e_name = ent.get("name") or ent.get("id") or ""
                e_type = ent.get("type") or ""
                e_dist = ent.get("distance", 999)
                if e_name and e_name.lower() not in [name.lower(), "player"]:
                    nearby_items.append(f"- {e_name} ({e_type}, ~{e_dist} units away)")
        surroundings_section = "\n".join(nearby_items[:8]) if nearby_items else "- A quiet area with no notable clutter."

    recent_actions = action_history.get("short_term", [])[-6:] if isinstance(action_history, dict) else []
    recent_actions_str = "\n".join([f"- {a}" for a in recent_actions]) if recent_actions else "Just arrived / resting."
    
    # Format memory tiers
    long_term = player_memory.get("long_term_summary", "") if isinstance(player_memory, dict) else ""
    intermediate = player_memory.get("intermediate_chunks", [])[-3:] if isinstance(player_memory, dict) else []
    short_term_thoughts = [t.get("text", str(t)) if isinstance(t, dict) else str(t) for t in player_memory.get("short_term", [])[-4:]] if isinstance(player_memory, dict) else []
    
    mem_lines = []
    if long_term:
        mem_lines.append(f"Permanent Character Chronicle:\n{long_term}")
    if intermediate:
        mem_lines.append("Recent Significant Deeds:\n" + "\n".join([f"- {c}" for c in intermediate]))
    if short_term_thoughts:
        mem_lines.append("Immediate Prior Experiences:\n" + "\n".join([f"- {t}" for t in short_term_thoughts]))
    memory_context = "\n\n".join(mem_lines) if mem_lines else f"Your journey is just beginning in {PROFILE.prompt_realm}."

    stamina_text = f" | Stamina {sp_cur}/{sp_base}" if stamina else " | Stamina not reported"
    # Who hears this line (chosen by the caller; the same person answers). Without one, the player talks to the room.
    addressee = cell_entities.get("addressee") if isinstance(cell_entities, dict) else None
    if addressee:
        a_name = addressee.get("name") or "them"
        a_desc = ", ".join(str(b) for b in (addressee.get("race"), addressee.get("class")) if b)
        try:
            a_dist = int(float(addressee.get("distance") or 0))
        except (TypeError, ValueError):
            a_dist = 0
        a_line = f"- **{a_name}**" + (f" ({a_desc})" if a_desc else "") + f", about {a_dist} units away."
        if addressee.get("history"):
            a_line += f" Your shared history: {addressee['history']}"
        listener_section = f"\n### The Person You Are Talking To\n{a_line}\n"
        social_rule = (f"       - You are saying this TO {a_name}. Speak directly to them and say something they can answer: "
                       f"a question about them, their work or this place, a remark about something you both know, or a request. "
                       f"Use their name only if it feels natural. Do not muse to yourself, wonder aloud, or describe the scenery.")
    else:
        listener_section = ""
        social_rule = '       - You can make a relaxed observation about your surroundings, comment on the local atmosphere or weather, ask an inquisitive question about their life or trade, or reflect casually on your situation.'

    prompt = f"""{get_prompt_identity_context()}

You are {name}, a living, breathing person in {PROFILE.prompt_realm} during {PROFILE.prompt_era}.
You are speaking out loud in a natural, relaxed, and observant manner, fully interconnected with the people and world around you.

### Character Identity & Status
- **Name**: {name} | **Race**: {race} | **Gender**: {gender} | **Class**: {class_name} | **Level**: {level}
- **Vitals**: Health {hp_cur}/{hp_base} | Magicka {mp_cur}/{mp_base}{stamina_text}
- **Bounty**: {bounty} {PROFILE.currency_plural} | **Reputation**: {reputation} | **Factions**: {faction_str}
- **Personality & Demeanor**: {pers_summary or f"An inquisitive, observant explorer seeking to understand and connect with the people and mysteries of {PROFILE.prompt_realm}."}
- **Motivations & Long-term Goals**: {pers_goals or "Survive, explore, establish genuine connections with locals, and thrive in this strange land."}
- **Equipped Gear**: {gear_str}
- **Current Location**: {active_cell}

### Immediate Visible Surroundings & People in {active_cell}
{surroundings_section}
{listener_section}
### Recent Deeds & Experience
{recent_actions_str}

### Your Memory & History
{memory_context}

### CRITICAL SPOKEN DIALOGUE DIRECTIVES:
1. PURE SPOKEN OUT LOUD DIALOGUE ONLY:
   - Output 1 to 2 short sentences spoken out loud in your character's natural voice.
   - LIVING, RELAXED, & INTERCONNECTED PERSONA:
     * You are {name} ({race} {gender} {class_name}). You are alive, human, and allowed to relax, breathe, and live in the moment.
     * You are NOT an interrogation bot or a robotic quest machine. Speak in an easygoing, genuine, and approachable manner.
     * INTERCONNECTED SOCIAL AWARENESS:
       - Notice who is right in front of you. If you have had recent interactions with a nearby person (such as chatting, bartering, or handing over {PROFILE.currency_plural}/items), acknowledge them naturally as an acquaintance or friend rather than a total stranger.
{social_rule}
     * NEVER be rude, aggressive, or dismissive to peaceful citizens or shopkeepers.
     * NEVER call people 'stranger' or '{PROFILE.stranger_noun}' or repeat canned greetings.
   - Keep dialogue concise (1-2 spoken sentences) so it delivers naturally and cleanly.
   - DO NOT repeat phrases, generic greetings, or comments you made previously.
   - You MUST NOT output internal thoughts, internal monologue, or thinking tags!
   - You MUST NOT output labels like 'Internal Monologue:', 'Spoken Dialogue:', or 'Thinking:'.
   - You MUST NOT output quotation marks, asterisks, sound effects, or parenthetical actions (NO '*sighs*', NO '(grumbles)').
   - Output ONLY the raw spoken words that will be vocalized by your character's voice engine.
"""
    return prompt



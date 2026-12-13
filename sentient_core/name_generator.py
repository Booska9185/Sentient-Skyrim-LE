"""Deterministic, canon-safe generic NPC names for the active game.

The shared Creation modules are byte-identical across Skyrim LE, Skyrim SE and Fallout 4, so this
module picks the naming rules by PROFILE.universe: Elder Scrolls cultures (Nord, Dunmer, Imperial,
Khajiit, Argonian, ...) for Skyrim, Fallout's post-war Americana for Fallout 4. Callers use it exactly
as before (generate_lore_name, is_generic_actor_name, classify_creature_category, ...).
"""
from __future__ import annotations

from sentient_game_profile import PROFILE as _PROFILE

if _PROFILE.universe == "tes":
    from . import _names_tes as _impl
else:
    from . import _names_fallout as _impl

globals().update({k: v for k, v in vars(_impl).items() if not (k.startswith("__") and k.endswith("__"))})

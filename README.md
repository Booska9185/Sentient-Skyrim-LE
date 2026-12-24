# Sentient Skyrim LE 1.1

Living-world voiced AI NPCs, group conversations, save-linked memory, and a Live 3D Map for **The Elder Scrolls V: Skyrim — Legendary Edition** (`TESV.exe 1.9.32.0` + `SKSE 1.07.03`). Tested on the original LE engine with the stock official masters (Skyrim, Update, Dawnguard, HearthFires, Dragonborn) and Sentient. Other load orders and modded actors are not universally certified by these representative tests.

## What Sentient Does
- **Hands-Free Voiced Dialogue:** Speak into your microphone (`F7` hands-free or `F6` target talk, `F10` speak aloud). NPCs answer in 3D positional audio with native FaceGen lip sync in voices cloned locally from your own Skyrim archives.
- **Dynamic Group Scenes:** Nearby NPCs walk over to meet up, face one another, hold voiced multi-turn conversations one line at a time (`F8` listening in), and return cleanly to their routines afterward.
- **Full World Sentience:** Canon NPCs, uniquely named generic NPCs, modded actors, and creatures/wildlife (including skeevers; configurable via `CREATURE_SPEECH` in the Control Panel) maintain persistent memories linked to your save timeline.
- **Model Options:** Local models via LM Studio or configured Gemini / OpenRouter providers. Free-only cloud routing rejects paid requests; speed and quality vary by model.
- **Live 3D Map & Web Control Panel (`http://127.0.0.1:50008`):** Real-time 3D world and textured local maps, character sheet, inventory, quests, NPC directory, memories, save timelines, story director, and health diagnostics — rendered live from your own game archives without shipping any Bethesda assets.

## Installation

### Option 1: Windows One-Click Bundle (Easiest, Python Included)
1. Download **`Sentient.Skyrim.LE-1.1-One-Click.zip`** from [**GitHub Releases**](../../releases).
2. Install with Mod Organizer 2 or Vortex (or extract next to `TESV.exe`) and enable **`Sentient.esp`**.
3. Double-click **`Install Sentient.cmd`** (in MO2: right-click the mod -> *Open in Explorer*) and press **Install everything** to unpack Python 3.12.10, copy Sentient into your Skyrim folder, install `whisper.cpp`, and run the required NPC voice setup (uses `Tools\Audio\xwmaencode.exe` from the free Skyrim SE or Fallout 4 Creation Kit).
4. Double-click **Play Sentient Skyrim LE** on your desktop (or launch SKSE from MO2).

### Option 2: Nexus Mods Edition (No `.cmd`, No Bundled Runtime)
1. Download **`Sentient.Skyrim.LE-1.1-Nexus.zip`** from GitHub Releases.
2. Install **Python 3.12** from [python.org](https://www.python.org/downloads/) (tick **"Add python.exe to PATH"**).
3. Double-click **`sentient_skyrimle_setup.pyw`** and follow the guided setup, including required voice setup.

### Option 3: Building the Native SKSE Plugin from Source
Native C++ source for `SkyrimLEAIChat.dll` lives in [`src/SkyrimLEAIChat/`](src/SkyrimLEAIChat/) (`build.bat` compiles with 32-bit MSVC against `TESV.exe 1.9.32.0` / `SKSE 1.07.03`).

See [`README_INSTALL.txt`](README_INSTALL.txt) for complete setup instructions and [`RELEASE_NOTES.txt`](RELEASE_NOTES.txt) for version history.

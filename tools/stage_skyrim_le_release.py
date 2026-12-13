"""Stage and package Sentient Skyrim LE 2.0 for Nexus Mods and GitHub."""
from __future__ import annotations

import json
import py_compile
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(r"C:\BETHESDA MODDING")
LE = ROOT / "Steam" / "steamapps" / "common" / "skyrim"
INSTALLER = ROOT / "Sentient Installer"
RELEASE_DIR = LE / "release" / "Sentient Skyrim LE"
STAGING_OUT = ROOT / "release-staging" / "Sentient Skyrim LE 2.0"
GITHUB_REPO = LE / "github-repo"

VERSION = "2.0"
TITLE = "Sentient Skyrim LE"

RELEASE_NOTES = """Sentient Skyrim LE 2.0
TESV.exe 1.9.32.0 + SKSE 1.07.03

WHAT'S NEW IN 2.0
- Natural NPC-to-NPC and group conversations: nearby NPCs walk over to meet up, face one another, speak one voiced line at a time with native 3D Say and FaceGen lip sync, and return cleanly to their normal routines afterward.
- Close NPC pairs hold full conversations in place instead of collapsing into single barks, while combat, furniture use, and active vanilla scenes are handled per actor without shutting Sentient down.
- Tuned for Google Gemma 4 E2B (google/gemma-4-e2b) as the fast local baseline with nearly instant first lines and no video-memory spill.
- Live 3D World Map and Local Map in the Control Panel with textured buildings, terrain detail, live actor poses, and zero save-load blocking.
- Full sentient world: every NPC and creature (including wildlife such as skeevers, configurable in the Control Panel) has persistent save-linked memory, distinct cloned voices, organic quests, rumors, parley/tolls, guidance, and lessons.
- Mod Organizer 2 Sentient Startup integration and one-click desktop launch support.

CORE FEATURES
- Hands-free microphone and hotkey speech (F6 talk, F7 microphone toggle, F8 listening in, F10 speak your mind, Y/N accept or decline offers).
- Required voice cloning and lip sync built locally on your PC from your own Skyrim voice archives via XTTS v2 and Creation Kit xwmaencode.exe (no Bethesda audio or artwork is shipped).
- Eleven-page Control Panel at http://127.0.0.1:50008 decorated live from your own game archives: live 3D/local maps, character overview, inventory, quests, hold bounties & factions, NPC directory, memories & save timelines, world knowledge, story director, gameplay switches, and health diagnostics.
"""

README_NEXUS = """Sentient Skyrim LE 2.0 - INSTALL (Nexus Mods Edition)
=====================================================

Talk to anyone in Skyrim Legendary Edition with your microphone. NPCs (and creatures across the world, including wildlife such as skeevers — configurable in Gameplay settings) answer aloud in voices cloned from their own voice types with native 3D sound and lip sync, remember what you said across save timelines, walk over to meet up for natural line-by-line group conversations, and go back to their routines afterward.

REQUIREMENTS (install these first)
----------------------------------
1. Skyrim Legendary Edition (original 32-bit Skyrim, TESV.exe 1.9.32.0). No DLC is required; Dawnguard, Hearthfire, Dragonborn, and modded NPCs are supported.
   (Skyrim Special Edition / Anniversary Edition uses Sentient Skyrim SE instead.)
2. SKSE 1.07.03 for TESV.exe 1.9.32.0: https://skse.silverlock.org/
3. Python 3.11, 3.12, or 3.13 from https://www.python.org/downloads/ (tick "Add python.exe to PATH").
4. A microphone.
5. An AI model:
   - Local (recommended, free & private): LM Studio (https://lmstudio.ai) running google/gemma-4-e2b on http://127.0.0.1:1234/v1 for instant first lines and zero VRAM spill.
   - Cloud option: Google Gemini or OpenRouter API key configured in .env or the Control Panel.
6. Required voice setup tool: xwmaencode.exe from the free Skyrim Special Edition or Fallout 4 Creation Kit on Steam (Tools\\Audio\\xwmaencode.exe). Setup uses it locally on your PC to extract reference voice clips from your own game archives.

INSTALL
-------
1. Install Sentient Skyrim LE-2.0-Nexus.zip with Mod Organizer 2 or Vortex (the FOMOD installs Data\\Sentient.esp, Data\\SEQ\\Sentient.seq, and Data\\SKSE\\Plugins\\SkyrimLEAIChat.dll), or extract it into your Skyrim folder (next to TESV.exe). Enable Sentient.esp.
2. Double-click sentient_skyrimle_setup.pyw (in Mod Organizer 2: right-click the mod -> Open in Explorer).
   Confirm your Skyrim folder and click "Install everything":
   - Copies Sentient's runtime files into your real Skyrim folder (so memories and voice caches persist cleanly);
   - Installs whisper.cpp speech recognition + Silero VAD into tools\\whisper;
   - Runs the required NPC voice setup (tools\\voice-clone\\setup_voice.py), cloning voices locally from YOUR game files after you accept the Coqui XTTS v2 non-commercial license;
   - Installs the Mod Organizer 2 Sentient Startup plugin when MO2 manages your game.

PLAY
----
1. Start LM Studio's local server with google/gemma-4-e2b loaded (skip if using a cloud API key).
2. Double-click sentient_skyrimle_launcher.pyw and click "Start the AI" (or launch SKSE directly from MO2 once Sentient Startup is enabled). The Control Panel opens at http://127.0.0.1:50008.
3. Launch Skyrim LE via skse_loader.exe.

HOTKEYS (customizable in the Control Panel)
-------------------------------------------
F6   Talk to the target under your crosshair (press again to end)
F7   Toggle hands-free microphone listening on/off
F8   Toggle listening in to nearby NPC group conversations on/off
F10  Speak your mind aloud; nearby characters may answer
Y/N  Accept or decline an offered trade, gift, or truce

CONTROL PANEL & LIVE 3D MAP
---------------------------
http://127.0.0.1:50008 opens when the AI starts. Includes the live 3D World Map and textured Local Map, character sheet, inventory, quests, people & memories, save timelines, story director, creature-speech & gameplay switches, and health diagnostics. All game icons and textures are read directly from your own BSA archives at runtime; no Bethesda assets are distributed in this archive.

AI DISCLOSURE & CREDITS
-----------------------
Dialogue is generated by your chosen local or cloud LLM (default: Google Gemma 4 E2B) and voiced locally via Coqui XTTS v2 (non-commercial license) using voice references extracted on your machine from your own copy of Skyrim. Speech recognition uses whisper.cpp and Silero VAD (MIT). Parts of this mod's code and documentation were created with AI assistance.
"""

README_ONE_CLICK = """Sentient Skyrim LE 2.0 - ONE-CLICK BUNDLE (GitHub Edition)
==========================================================

1. Install Sentient Skyrim LE-2.0-One-Click.zip with Mod Organizer 2 or Vortex, or extract it into your Skyrim folder (next to TESV.exe). Enable Sentient.esp.
2. Double-click "Install Sentient.cmd" (in MO2: right-click the mod -> Open in Explorer).
   - Unpacks an unmodified official Python 3.12.10 runtime into %LOCALAPPDATA%\\Sentient\\python-3.12.10 (never modifies system PATH).
   - Copies Sentient into your Skyrim folder, installs speech recognition and runs the required XTTS NPC voice setup (requires Creation Kit's Tools\\Audio\\xwmaencode.exe), optionally installs LM Studio + google/gemma-4-e2b, configures MO2 Sentient Startup, and creates a "Play Sentient Skyrim LE" desktop shortcut.
3. Double-click "Play Sentient Skyrim LE" on your desktop (or launch SKSE through MO2).
"""

NEXUS_UPLOAD_NOTES = """Sentient Skyrim LE 2.0

Main file to upload: Sentient Skyrim LE-2.0-Nexus.zip
Version: 2.0

File description
Living-world voiced AI NPCs, group conversations, save-linked memory, and Live 3D Map for Skyrim Legendary Edition (TESV.exe 1.9.32.0 + SKSE 1.07.03). Tuned for Gemma 4 E2B with native 3D lip-synced voices.

Changelog
- NPCs walk over to meet up, face one another, hold voiced line-by-line group conversations via native 3D Say + lip sync, and return cleanly to their normal routines afterward.
- Close NPC pairs hold full conversations instead of collapsing into barks; per-actor combat, furniture, and vanilla-scene handling keeps Sentient running cleanly.
- Fast local baseline tuned for Google Gemma 4 E2B (google/gemma-4-e2b) with nearly instant first lines and zero VRAM spill.
- Live 3D World Map and textured Local Map in the Web Control Panel (http://127.0.0.1:50008) with non-blocking live pose updates across save loads.
- Full world sentience: every NPC and creature (including wildlife such as skeevers; configurable in Gameplay switches) has persistent memories, cloned voices, rumors, parley/tolls, guidance, and lessons.
- Added Mod Organizer 2 Sentient Startup plugin support.
"""

GITHUB_RELEASE_MD = """# Sentient Skyrim LE 2.0

Living-world voiced AI overhaul and Live 3D Map for **The Elder Scrolls V: Skyrim — Legendary Edition** (`TESV.exe 1.9.32.0` + `SKSE 1.07.03`).

## Highlights
- **Natural NPC Group Conversations:** Nearby NPCs walk over to meet up, face each other, hold voiced line-by-line conversations with native 3D `Say` playback and FaceGen `.lip` sync, and return to their normal routines afterward.
- **Gemma 4 E2B Baseline:** Tuned for `google/gemma-4-e2b` in LM Studio with nearly instant first lines and no video-memory spill (cloud Gemini and OpenRouter also supported).
- **Required Local Voice Cloning & Speech Recognition:** Clones distinct NPC voices on your PC from your own Skyrim BSA archives using XTTS v2 + Creation Kit `xwmaencode.exe`, paired with local `whisper.cpp` + Silero VAD hands-free microphone chat.
- **Full World Sentience:** Canon NPCs, generic guards/bandits (given lore-accurate names), modded NPCs, and creatures/wildlife (including skeevers — configurable in the Control Panel) think, remember across branched save timelines, trade, parley, guide, and teach.
- **Live 3D Map & Control Panel (`http://127.0.0.1:50008`):** Live 3D World Map and textured Local Map with non-blocking pose telemetry across save loads.

## Downloads
- **`Sentient Skyrim LE-2.0-One-Click.zip`** *(Recommended for Windows)* — Includes `Install Sentient.cmd`, `Play Sentient.cmd`, and the official Python `3.12.10` runtime archive.
- **`Sentient Skyrim LE-2.0-Nexus.zip`** *(Nexus Mods Edition)* — Pure Python source + SKSE DLL + `Sentient.esp` FOMOD archive (no `.cmd` scripts or bundled Python zip).
"""

GITHUB_README_MD = """# Sentient Skyrim LE

Living-world voiced AI NPCs, group conversations, save-linked memory, and a Live 3D Map for **The Elder Scrolls V: Skyrim — Legendary Edition** (`TESV.exe 1.9.32.0` + `SKSE 1.07.03`).

## What Sentient Does
- **Hands-Free Voiced Dialogue:** Speak into your microphone (`F7` hands-free or `F6` target talk, `F10` speak aloud). NPCs answer in 3D positional audio with native FaceGen lip sync in voices cloned locally from your own Skyrim archives.
- **Dynamic Group Scenes:** Nearby NPCs walk over to meet up, face one another, hold voiced multi-turn conversations one line at a time (`F8` listening in), and return cleanly to their routines afterward.
- **Full World Sentience:** Canon NPCs, uniquely named generic NPCs, modded actors, and creatures/wildlife (including skeevers; configurable via `CREATURE_SPEECH` in the Control Panel) maintain persistent memories linked to your save timeline.
- **Fast Local Baseline:** Tuned for **`google/gemma-4-e2b`** via LM Studio (`http://127.0.0.1:1234/v1`) for nearly instant first lines and zero VRAM spill, with optional Gemini / OpenRouter support.
- **Live 3D Map & Web Control Panel (`http://127.0.0.1:50008`):** Real-time 3D world and textured local maps, character sheet, inventory, quests, NPC directory, memories, save timelines, story director, and health diagnostics — rendered live from your own game archives without shipping any Bethesda assets.

## Installation

### Option 1: Windows One-Click Bundle (Easiest, Python Included)
1. Download **`Sentient Skyrim LE-2.0-One-Click.zip`** from [**GitHub Releases**](../../releases).
2. Install with Mod Organizer 2 or Vortex (or extract next to `TESV.exe`) and enable **`Sentient.esp`**.
3. Double-click **`Install Sentient.cmd`** (in MO2: right-click the mod -> *Open in Explorer*) and press **Install everything** to unpack Python 3.12.10, copy Sentient into your Skyrim folder, install `whisper.cpp`, and run the required NPC voice setup (uses `Tools\\Audio\\xwmaencode.exe` from the free Skyrim SE or Fallout 4 Creation Kit).
4. Double-click **Play Sentient Skyrim LE** on your desktop (or launch SKSE from MO2).

### Option 2: Nexus Mods Edition (No `.cmd`, No Bundled Runtime)
1. Download **`Sentient Skyrim LE-2.0-Nexus.zip`** from Nexus Mods (or GitHub Releases).
2. Install **Python 3.12** from [python.org](https://www.python.org/downloads/) (tick **"Add python.exe to PATH"**).
3. Double-click **`sentient_skyrimle_setup.pyw`** and follow the guided setup, including required voice setup.

### Option 3: Building the Native SKSE Plugin from Source
Native C++ source for `SkyrimLEAIChat.dll` lives in [`src/SkyrimLEAIChat/`](src/SkyrimLEAIChat/) (`build.bat` compiles with 32-bit MSVC against `TESV.exe 1.9.32.0` / `SKSE 1.07.03`).

See [`README_INSTALL.txt`](README_INSTALL.txt) for complete setup instructions and [`RELEASE_NOTES.txt`](RELEASE_NOTES.txt) for version history.
"""

GITIGNORE = """__pycache__/
*.py[cod]
*.bak
*.log
*.tmp
.env
.sentient_launcher.json
.sentient_mo2.json
daemon_ready.json
npc_mind_data/
release/
src/SkyrimLEAIChat/build/
src/SkyrimLEAIChat/build-release/
src/SkyrimLEAIChat/*.log
"""


def clean_env_template(raw: str) -> str:
    return raw.replace(
        "# Set VOICE_OUTPUT_ENABLED=false or MIC_ENABLED=false if playing subtitle-only.\n",
        "# Speech recognition and XTTS voice cloning are core Sentient services installed during setup.\n",
    )


def build_fomod_xml(include_oneclick: bool) -> bytes:
    root = ET.Element(
        "config",
        {
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
            "xsi:noNamespaceSchemaLocation": "http://qconsulting.ca/fo3/ModConfig5.0.xsd",
        },
    )
    mod_name = ET.SubElement(root, "moduleName")
    mod_name.text = TITLE
    req = ET.SubElement(root, "requiredInstallFiles")
    for folder, dest in [
        ("Data", ""),
        ("sentient_core", "sentient_core"),
        ("sentient_data", "sentient_data"),
        ("voice_core", "voice_core"),
        ("fallout3_adapters", "fallout3_adapters"),
        ("tools", "tools"),
    ]:
        ET.SubElement(req, "folder", source=folder, destination=dest, priority="0")

    base_files = [
        "main.py",
        "game_ipc.py",
        "game_lore.py",
        "game_memory.py",
        "prompt_generator.py",
        "voice_adapter.py",
        "creation_lip.py",
        "sentient_game_profile.py",
        "sentient_components.py",
        "sentient_mo2.py",
        "sentient_mo2_start.py",
        "env_template.txt",
        "README_INSTALL.txt",
        "RELEASE_NOTES.txt",
        "VERSION.txt",
        "package.json",
        "release_manifest.json",
        "sentient_skyrimle_setup.pyw",
        "sentient_skyrimle_launcher.pyw",
    ]
    if include_oneclick:
        base_files += [
            "sentient_oneclick.py",
            "Install Sentient.cmd",
            "Play Sentient.cmd",
            "README_ONE_CLICK.txt",
        ]
    for fname in base_files:
        ET.SubElement(req, "file", source=fname, destination=fname, priority="0")
    if include_oneclick:
        ET.SubElement(req, "folder", source="runtime", destination="runtime", priority="0")

    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def build_info_xml() -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<fomod>\n"
        f"  <Name>{TITLE}</Name>\n"
        "  <Author>Booska</Author>\n"
        f"  <Version>{VERSION}</Version>\n"
        "  <Website>https://github.com/Booska9185/Sentient-Skyrim-LE</Website>\n"
        "  <Description>Voiced AI NPCs, group conversations, save-linked memory, and Live 3D Map for Skyrim Legendary Edition (SKSE 1.9.32.0).</Description>\n"
        "</fomod>\n"
    ).encode("utf-8")


def collect_base_entries() -> dict[str, bytes]:
    entries: dict[str, bytes] = {}

    # Native Data files (latest compiled DLL + scene-hold Sentient.esp + SEQ)
    entries["Data/Sentient.esp"] = (LE / "Data" / "Sentient.esp").read_bytes()
    entries["Data/SEQ/Sentient.seq"] = (LE / "Data" / "SEQ" / "Sentient.seq").read_bytes()
    entries["Data/SKSE/Plugins/SkyrimLEAIChat.dll"] = (
        LE / "Data" / "SKSE" / "Plugins" / "SkyrimLEAIChat.dll"
    ).read_bytes()

    # Top-level runtime Python files from live Skyrim LE directory
    for fname in [
        "main.py",
        "game_ipc.py",
        "game_lore.py",
        "game_memory.py",
        "prompt_generator.py",
        "voice_adapter.py",
        "creation_lip.py",
        "sentient_game_profile.py",
        "sentient_mo2.py",
        "sentient_mo2_start.py",
    ]:
        entries[fname] = (LE / fname).read_bytes()

    # Installer / Launcher / Components from work/skyrimle (required-voice updated versions)
    work_le = INSTALLER / "work" / "skyrimle"
    for fname in [
        "sentient_skyrimle_setup.pyw",
        "sentient_skyrimle_launcher.pyw",
        "sentient_components.py",
    ]:
        entries[fname] = (work_le / fname).read_bytes()

    # sentient_core (all live .py and panel.html, no .bak or __pycache__)
    for f in sorted((LE / "sentient_core").iterdir()):
        if f.is_file() and f.suffix in {".py", ".html"} and not f.name.endswith(".bak"):
            entries[f"sentient_core/{f.name}"] = f.read_bytes()

    # voice_core
    for f in sorted((LE / "voice_core").iterdir()):
        if f.is_file() and f.suffix == ".py" and not f.name.endswith(".bak"):
            entries[f"voice_core/{f.name}"] = f.read_bytes()

    # fallout3_adapters
    for f in sorted((LE / "fallout3_adapters").iterdir()):
        if f.is_file() and f.suffix == ".py" and not f.name.endswith(".bak"):
            entries[f"fallout3_adapters/{f.name}"] = f.read_bytes()

    # sentient_data (read-only ESM lookup tables from release dir / live sentient_data)
    data_src = RELEASE_DIR / "sentient_data"
    for f in sorted(data_src.iterdir()):
        if f.is_file() and f.suffix in {".csv", ".json"}:
            live_candidate = LE / "sentient_data" / f.name
            src_file = live_candidate if live_candidate.exists() else f
            entries[f"sentient_data/{f.name}"] = src_file.read_bytes()

    # tools/voice-clone
    vc_dir = RELEASE_DIR / "tools" / "voice-clone"
    for f in sorted(vc_dir.iterdir()):
        if f.is_file() and not f.name.endswith(".bak"):
            live_vc = LE / "tools" / "voice-clone" / f.name
            src_file = live_vc if live_vc.exists() else f
            entries[f"tools/voice-clone/{f.name}"] = src_file.read_bytes()

    # Metadata & docs
    raw_env = (RELEASE_DIR / "env_template.txt").read_text(encoding="utf-8", errors="replace")
    entries["env_template.txt"] = clean_env_template(raw_env).encode("utf-8")
    entries["VERSION.txt"] = f"{TITLE} {VERSION}\n".encode("utf-8")
    entries["RELEASE_NOTES.txt"] = RELEASE_NOTES.encode("utf-8")
    entries["README_INSTALL.txt"] = README_NEXUS.encode("utf-8")

    pkg_path = RELEASE_DIR / "package.json"
    pkg = json.loads(pkg_path.read_text(encoding="utf-8")) if pkg_path.exists() else {"name": "sentient-skyrim-le"}
    pkg["version"] = VERSION
    entries["package.json"] = (json.dumps(pkg, indent=2) + "\n").encode("utf-8")
    entries["fomod/info.xml"] = build_info_xml()

    return entries


def finalize_entries(base: dict[str, bytes], include_oneclick: bool) -> dict[str, bytes]:
    out = dict(base)
    out["fomod/ModuleConfig.xml"] = build_fomod_xml(include_oneclick=include_oneclick)
    if include_oneclick:
        dist_le = INSTALLER / "dist" / "skyrimle"
        out["sentient_oneclick.py"] = (LE / "sentient_oneclick.py").read_bytes()
        out["Install Sentient.cmd"] = (dist_le / "Install Sentient.cmd").read_bytes()
        out["Play Sentient.cmd"] = (dist_le / "Play Sentient.cmd").read_bytes()
        out["README_ONE_CLICK.txt"] = README_ONE_CLICK.encode("utf-8")
        out["runtime/sentient-python-3.12.10.zip"] = (
            INSTALLER / "dist" / "sentient-python-3.12.10.zip"
        ).read_bytes()

    manifest = {
        "format": 1,
        "name": TITLE,
        "version": VERSION,
        "files": sorted(list(out.keys()) + ["release_manifest.json"]),
    }
    out["release_manifest.json"] = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    return out


def verify_python_compiles(entries: dict[str, bytes]) -> int:
    checked = 0
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        for rel, data in entries.items():
            if rel.endswith((".py", ".pyw")):
                target = tmp_path / rel.replace("/", "_")
                if target.suffix == ".pyw":
                    target = target.with_suffix(".py")
                target.write_bytes(data)
                py_compile.compile(str(target), doraise=True)
                checked += 1
    return checked


def write_zip(target: Path, entries: dict[str, bytes]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel in sorted(entries.keys()):
            comp = zipfile.ZIP_STORED if rel.endswith(".zip") else zipfile.ZIP_DEFLATED
            zf.writestr(rel, entries[rel], compress_type=comp)
    tmp.replace(target)


def sync_folder_from_entries(dest: Path, entries: dict[str, bytes]) -> None:
    if dest.exists():
        for item in dest.iterdir():
            if item.name == ".git":
                continue
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()
    else:
        dest.mkdir(parents=True, exist_ok=True)

    for rel, data in entries.items():
        if rel.startswith("runtime/"):
            continue
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def stage_github_repo(nexus_entries: dict[str, bytes]) -> None:
    repo_entries = dict(nexus_entries)
    repo_entries["sentient_oneclick.py"] = (LE / "sentient_oneclick.py").read_bytes()
    repo_entries["README.md"] = GITHUB_README_MD.encode("utf-8")
    repo_entries[".gitignore"] = GITIGNORE.encode("utf-8")

    # Include clean native SKSE C++ source & build scripts
    src_root = LE / "src" / "SkyrimLEAIChat"
    for f in sorted(src_root.rglob("*")):
        if not f.is_file():
            continue
        rel_src = f.relative_to(src_root).as_posix()
        if rel_src.startswith(("build/", "build-release/")):
            continue
        if f.name.endswith((".bak", ".log", ".obj", ".exp", ".lib", ".map", ".pdb")):
            continue
        if f.suffix.lower() in {".cpp", ".h", ".bat", ".ps1", ".md"}:
            repo_entries[f"src/SkyrimLEAIChat/{rel_src}"] = f.read_bytes()

    # Include ESP builder tools
    for tool_file in sorted((LE / "tools").glob("*.py")):
        repo_entries[f"tools/{tool_file.name}"] = tool_file.read_bytes()

    GITHUB_REPO.mkdir(parents=True, exist_ok=True)
    if not (GITHUB_REPO / ".git").exists():
        subprocess.run(["git", "init", "-b", "main"], cwd=GITHUB_REPO, check=True)
    sync_folder_from_entries(GITHUB_REPO, repo_entries)
    subprocess.run(["git", "add", "-A"], cwd=GITHUB_REPO, check=True)
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=GITHUB_REPO, capture_output=True, text=True, check=True
    )
    if status.stdout.strip():
        subprocess.run(
            ["git", "commit", "-m", "Release Sentient Skyrim LE 2.0"],
            cwd=GITHUB_REPO,
            check=True,
        )


def main() -> None:
    base = collect_base_entries()
    nexus_entries = finalize_entries(base, include_oneclick=False)
    oneclick_entries = finalize_entries(base, include_oneclick=True)

    checked = verify_python_compiles(oneclick_entries)
    print(f"Compiled {checked} Python files cleanly.")

    # Refresh release/Sentient Skyrim LE unpacked directory
    sync_folder_from_entries(RELEASE_DIR, nexus_entries)

    # Write archives to both skyrim/release and workspace release-staging/Sentient Skyrim LE 2.0
    nexus_name = f"{TITLE}-{VERSION}-Nexus.zip"
    oneclick_name = f"{TITLE}-{VERSION}-One-Click.zip"

    for out_dir in (LE / "release", STAGING_OUT):
        out_dir.mkdir(parents=True, exist_ok=True)
        write_zip(out_dir / nexus_name, nexus_entries)
        write_zip(out_dir / oneclick_name, oneclick_entries)

    (STAGING_OUT / "Nexus upload notes.txt").write_text(NEXUS_UPLOAD_NOTES, encoding="utf-8")
    (STAGING_OUT / "GitHub release notes.md").write_text(GITHUB_RELEASE_MD, encoding="utf-8")

    stage_github_repo(nexus_entries)

    for zpath in (STAGING_OUT / nexus_name, STAGING_OUT / oneclick_name):
        print(f"{zpath}: {zpath.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()

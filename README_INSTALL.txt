Sentient Skyrim LE 1.1 - INSTALL (Nexus-format archive)
==============================================================

Living-world AI dialogue for original 32-bit Skyrim Legendary Edition, with save-linked memory, native group scenes and a Live 3D Map.

REQUIREMENTS
------------
1. Original Skyrim Legendary Edition, TESV.exe 1.9.32.0. Skyrim Special/Anniversary Edition is a separate runtime and uses Sentient Skyrim SE.
2. SKSE 1.07.03 from https://skse.silverlock.org/ installed separately.
3. Python 3.11, 3.12 or 3.13 from python.org (enable Add python.exe to PATH).
4. An AI model configured through the Control Panel or .env: compatible local model or configured cloud API credentials. The free-only cloud route has explicit zero-price safeguards. Do not share keys.
5. Microphone and cloned voices are optional for text/subtitle chat. If using cloned voices, setup uses xwmaencode.exe from your installed Creation Kit to extract reference voices from your own game archives; follow the applicable voice model license.

This release was tested on the original LE engine with Skyrim.esm, Update.esm, Dawnguard.esm, HearthFires.esm, Dragonborn.esm and Sentient.esp. Other load orders and modded actors are not universally certified by these representative tests; avoid assuming another configuration behaves identically.

INSTALL
-------
1. Install Sentient.Skyrim.LE-1.1-Nexus.zip through Mod Organizer 2 or Vortex, or extract it next to TESV.exe. Enable Sentient.esp. The FOMOD installs Data\Sentient.esp, Data\SEQ\Sentient.seq and Data\SKSE\Plugins\SkyrimLEAIChat.dll.
2. Run sentient_skyrimle_setup.pyw from the extracted folder (in MO2: right-click the mod and Open in Explorer), confirm your real Skyrim folder and select components you need. Existing saves, state, .env and profile settings should be retained; no optional model or voice installation is needed for cloud/text-only gameplay.
3. Start your configured AI through sentient_skyrimle_launcher.pyw, then launch original Skyrim via skse_loader.exe or your existing MO2 SKSE entry once the backend is ready. Control Panel: http://127.0.0.1:50008.
4. F6 direct talk, F7 microphone, F8 Listen, F10 player-led Auto talk; Y/N accepted/declined offers. Hotkeys are customizable.

Map, character, inventory, quests, people, memory and health diagnostics are available through the Control Panel. Game icons and textures are read from your own BSA archives at runtime; no stock executable, extender, renderer, user data, credentials or voice clips are included here.

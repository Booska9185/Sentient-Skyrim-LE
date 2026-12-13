Sentient Skyrim LE - NPC VOICE SERVER (optional)
================================================

Gives NPCs spoken voices cloned from Skyrim LE's own voice actors (XTTS v2).
Without it the mod works fine with subtitles only.

BEFORE YOU START
  Voice clips are built from your game's own voice archives (Skyrim - Voices.bsa and Skyrim - VoicesExtra.bsa),
  which store speech as xWMA. Decoding them needs xwmaencode.exe, which comes with the free Creation Kit for
  Fallout 4 or Skyrim Special Edition on Steam (Tools\Audio\xwmaencode.exe). Setup looks in your Skyrim
  folder and in the Skyrim Special Edition, Fallout 4 and Fallout 76 folders next to it. You can also point at a copy: setup_voice.py --xwma <path>.

ONE-TIME SETUP
  The game's setup window starts this for you. To run it by hand:
  1. Open a terminal in your Skyrim folder (File Explorer: click the address bar, type cmd, press Enter).
  2. Run:   python tools\voice-clone\setup_voice.py
  3. Type "I accept" when asked about the voice model license (see below).
  4. Wait. It downloads about 3-5 GB, builds voice clips from YOUR game's own voice files, and test-loads
     the voice model. Nothing from the game is shipped with the mod.
  5. Make sure VOICE_OUTPUT_ENABLED=true in .env (or set "NPC voices" to On in the Control Panel at
     http://127.0.0.1:50008).

From then on, just start the AI and the game. The mod starts the voice server by itself; voices begin about
20 seconds after launch, once the voice model has loaded.

YOUR GRAPHICS CARD
  Setup detects it and installs the matching build automatically:
  - NVIDIA (GTX 16xx and newer): fast, about 1 s per line.
  - AMD Radeon RX 6000 / 7000 / 9000 on Windows: GPU via AMD ROCm. Needs a recent Adrenalin driver.
  - Anything else: runs on the CPU, about 10 s per line.
  To force one: setup_voice.py --device nvidia|amd|cpu   (AMD: --amd-arch gfx1201, etc.)

VOICES
  speakers\ holds one clip per voice type: skyrim_<voicetype>.wav (e.g. skyrim_malenord.wav, skyrim_femaleelfhaughty.wav).
  NPCs with no clip of their own use the closest generic voice. Re-run setup_voice.py after installing voice
  mods (existing clips are kept).

LICENSE
  The XTTS v2 model is licensed under the Coqui Public Model License (CPML):
  free for non-commercial use only. https://coqui.ai/cpml
  Setup asks you to accept it; your acceptance is stored in LICENSE_ACCEPTED.txt.

TROUBLESHOOTING
  clone_server.log in this folder says which GPU is used and how long each line takes.

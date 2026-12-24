"""Nexus-safe first-run installer for Sentient Skyrim LE (ported from Sentient Vegas / Sentient Morrowind 4.2).

A Python source helper (no bundled executable). Mod Organizer 2 / Vortex users: install the archive as a mod, then
double-click this file from the mod's folder; it copies the Sentient files into your real Skyrim folder
(where TESV.exe is), because the AI writes its memories there. It never replaces saves or your existing
settings. Setup installs the required speech and voice components; only the local AI model is optional.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import sentient_components

try:
    import sentient_oneclick
except ImportError:  # an older download without the one-click kit
    sentient_oneclick = None


PACKAGE_ROOT = Path(__file__).resolve().parent
CONFIG_NAME = ".sentient_launcher.json"
GAME_KEY = "skyrimle"
GAME_EXE = "TESV.exe"
LOADER_EXE = "skse_loader.exe"
LAUNCHER = "sentient_skyrimle_launcher.pyw"
PRESERVE_RELATIVE = {
    Path(".env"),
    Path(".sentient_launcher.json"),
    Path("daemon_ready.json"),
    Path("daemon_debug.log"),
    Path("daemon_debug.log.old"),
    Path("Data/SKSE/Plugins/Sentient/actor_names.json"),
    Path("Data/SKSE/Plugins/Sentient/config/gameplay.json"),
    Path("Data/SKSE/Plugins/Sentient/config/hotkeys.json"),
}


def release_files() -> list[Path]:
    """Only files listed in the release manifest are ever copied (never game files)."""
    manifest = PACKAGE_ROOT / "release_manifest.json"
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        result = []
        for entry in payload.get("files", []):
            relative = Path(str(entry))
            if relative.is_absolute() or ".." in relative.parts:
                continue
            result.append(relative)
        # The manifest describes the package rather than itself, but installed launchers need it.
        if Path("release_manifest.json") not in result:
            result.append(Path("release_manifest.json"))
        return result
    except (OSError, ValueError, AttributeError):
        return []


def default_game_root() -> Path:
    """Prefer a nearby real Skyrim folder when the archive was extracted elsewhere (e.g. an MO2 mod folder)."""
    candidates = [PACKAGE_ROOT, PACKAGE_ROOT.parent, PACKAGE_ROOT.parent.parent]
    for env_key in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env_key)
        if base:
            candidates.append(Path(base) / "Steam" / "steamapps" / "common" / "Skyrim")
    for candidate in candidates:
        if (candidate / GAME_EXE).is_file():
            return candidate
    return PACKAGE_ROOT


def copy_package(destination: Path) -> tuple[int, int]:
    destination.mkdir(parents=True, exist_ok=True)
    copied = preserved = 0
    for relative in release_files():
        source = PACKAGE_ROOT / relative
        if not source.is_file():
            continue
        target = destination / relative
        if source.resolve() == target.resolve():
            continue
        if relative in PRESERVE_RELATIVE and target.exists():
            preserved += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied += 1
    return copied, preserved


class SetupWindow:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Sentient Skyrim LE Setup")
        self.root.resizable(False, False)
        self.destination = tk.StringVar(value=str(default_game_root()))
        self.status = tk.StringVar(value="Choose your Skyrim folder (the one with TESV.exe), then install.")

        frame = ttk.Frame(root, padding=16)
        frame.grid(sticky="nsew")
        ttk.Label(frame, text="Sentient Skyrim LE", font=("Segoe UI", 15, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(frame, text="This copies only Sentient files. It never replaces saves or your existing settings.",
                  wraplength=500).grid(row=1, column=0, columnspan=3, pady=(4, 14), sticky="w")
        ttk.Label(frame, text="Skyrim folder:").grid(row=2, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.destination, width=58).grid(row=3, column=0, columnspan=2, sticky="ew")
        ttk.Button(frame, text="Browse...", command=self.browse).grid(row=3, column=2, padx=(8, 0))
        self.parts = sentient_components.ComponentsPanel(frame, row=4)
        ttk.Label(frame, textvariable=self.status, wraplength=500).grid(row=5, column=0, columnspan=3, pady=(12, 12), sticky="w")
        self.install_button = ttk.Button(frame, text="Install everything", command=self.install)
        self.install_button.grid(row=6, column=0, columnspan=3, sticky="ew")

    def browse(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.destination.get() or str(PACKAGE_ROOT))
        if chosen:
            self.destination.set(chosen)

    def install(self) -> None:
        destination = Path(self.destination.get().strip().strip('"')).expanduser()
        if not (destination / GAME_EXE).is_file():
            if not messagebox.askyesno("Check the game path", f"{GAME_EXE} was not found there. Install the files anyway?"):
                return
        if not (destination / LOADER_EXE).is_file():
            messagebox.showwarning("SKSE needed", "SKSE does not look installed in this folder "
                                   f"({LOADER_EXE} is missing). Sentient needs SKSE 1.07.03 for Skyrim LE 1.9.32.0.")
        try:
            copied, preserved = copy_package(destination)
            (destination / CONFIG_NAME).write_text(json.dumps({"install_root": str(destination)}, indent=2) + "\n",
                                                  encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("Installation failed", str(exc))
            return
        self.status.set(f"Installed {copied} files; preserved {preserved} user/runtime files. Installing the ticked parts...")
        self.install_button.configure(state="disabled")
        if sentient_oneclick is not None:
            try:
                sentient_oneclick.unpack_runtime(PACKAGE_ROOT, self.parts.log)
            except (OSError, ValueError) as exc:
                self.parts.log(f"The private Python could not be unpacked: {exc}")

        def finished(failed: list[str]) -> None:
            self.install_button.configure(state="normal")
            note = f" These parts failed and can be retried: {', '.join(failed)}." if failed else ""
            required_failed = [name for name in failed if name in {"Speech recognition", "NPC voices"}]
            if required_failed:
                self.status.set("Required speech and voice setup did not finish." + note)
                messagebox.showerror("Required setup incomplete", "Complete these required steps, then run setup again:\n\n- " + "\n- ".join(required_failed))
                return
            done = f"Installed {copied} files; preserved {preserved} user/runtime files."
            if sentient_oneclick is not None:
                cfg = sentient_oneclick.GAMES[GAME_KEY]
                shortcut = ""
                try:
                    sentient_oneclick.play_shortcut(cfg, destination)
                    try:
                        sentient_oneclick.install_mo2_startup(destination, PACKAGE_ROOT, self.parts.log)
                    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                        self.parts.log(f"MO2 startup setup: {exc}")
                    shortcut = f" Your desktop now has 'Play {cfg['title']}'."
                except Exception as exc:
                    self.parts.log(f"Desktop shortcut: {exc}")
                problems = sentient_oneclick.install_checks(cfg, destination, PACKAGE_ROOT)
                self.status.set(f"{done}{note}{shortcut}")
                if problems:
                    messagebox.showwarning("Almost there", "Fix these, then play:\n\n- " + "\n- ".join(problems))
                    return
                if messagebox.askyesno(f"{cfg['title']} is ready",
                                       f"Everything is installed.{shortcut}\n\nPlay now? (starts LM Studio, the AI and the game)"):
                    pythonw = sentient_oneclick.runtime_python(windowed=True)
                    launcher = destination / cfg["launcher"]
                    if pythonw and launcher.is_file():
                        subprocess.Popen([str(pythonw), *sentient_oneclick.PY_FLAGS, str(launcher), "--play"], cwd=str(destination))
                        self.root.destroy()
                return
            self.status.set(f"Installed {copied} files; preserved {preserved} user/runtime files.{note} "
                            "Enable Sentient.esp in your load order.")
            if messagebox.askyesno("Sentient Skyrim LE is ready", "Installation is complete. Open the Sentient launcher now?"):
                launcher = destination / LAUNCHER
                if launcher.is_file():
                    os.startfile(str(launcher))

        self.parts.run(destination, finished)


if __name__ == "__main__":
    app = tk.Tk()
    SetupWindow(app)
    app.mainloop()

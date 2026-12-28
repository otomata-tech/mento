# PyInstaller build of mento for Windows and macOS (the build workflow runs it):
#   pyinstaller packaging/mento.spec --noconfirm
# One folder, two programs sharing it: `mento` (the CLI, console) and `mento-tray`
# (the panel icon, no console window). macOS: wrapped in Mento.app, whose main
# program is mento-tray, with `mento` next to it in Contents/MacOS.
import platform
import subprocess
import sys
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import (collect_all, collect_data_files, collect_submodules,
                                     copy_metadata)

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src" / "mento"
MAC = sys.platform == "darwin"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
ICON = str(ROOT / "packaging" / "macos" / "mento.icns") if MAC else str(SRC / "icons" / "mento.ico")

datas = [
    (str(SRC / "icons"), "mento/icons"),
    # Run as scripts under another Python (the WhisperX tool's), never imported here
    (str(SRC / "whisper_worker.py"), "mento"),
    (str(SRC / "local_whisper.py"), "mento"),
    *copy_metadata("mento"),  # mento --version
]
binaries = []
if MAC:
    # The system audio capture, a Swift program started by mac_audio.py. Its Info.plist is
    # embedded: it names the reason shown when macOS asks for the permission
    helper = ROOT / "build" / "mento-system-audio"
    helper.parent.mkdir(exist_ok=True)
    macos = ROOT / "packaging" / "macos"
    subprocess.run(["swiftc", "-O", "-target", f"{platform.machine()}-apple-macos14.2",
                    str(macos / "system_audio.swift"), "-o", str(helper),
                    "-Xlinker", "-sectcreate", "-Xlinker", "__TEXT", "-Xlinker", "__info_plist",
                    "-Xlinker", str(macos / "system_audio.plist")], check=True)
# Linux-only modules, and the worker that imports local_whisper as a top-level module
SKIP = {"mento.tray_appindicator", "mento.whisper_worker"}
hiddenimports = [m for m in collect_submodules("mento") if m not in SKIP]
hiddenimports += collect_submodules("pystray")  # its backend is imported by name

# The local engine (local_whisper.py) and ffmpeg
packages = ["imageio_ffmpeg"] + (["mlx"] if MAC else ["faster_whisper", "ctranslate2"])
for package in packages:
    d, b, h = collect_all(package)
    datas += d
    binaries += b
    hiddenimports += h
if MAC:
    # Its assets (mel filters, tokenizers) only: collect_all would also take
    # torch_whisper.py, the converter, which imports PyTorch
    datas += collect_data_files("mlx_whisper")

# mlx-whisper declares PyTorch but does not import it to transcribe
EXCLUDES = ["torch", "torchvision", "torchaudio", "tkinter", "matplotlib", "IPython", "pytest"]


def analysis(script):
    return Analysis([str(ROOT / "packaging" / script)], pathex=[str(ROOT / "src")],
                    datas=datas, binaries=binaries, hiddenimports=hiddenimports,
                    excludes=EXCLUDES, noarchive=False)


def program(a, name, console):
    return EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name=name, console=console,
               icon=ICON, argv_emulation=False, codesign_identity=None,
               entitlements_file=None)


tray = analysis("entry_tray.py")
cli = analysis("entry_cli.py")
# The first program of the folder is the app's main one on macOS
coll = COLLECT(program(tray, "mento-tray", console=False), tray.binaries, tray.datas,
               program(cli, "mento", console=True), cli.binaries, cli.datas,
               *([[("mento-system-audio", str(helper), "EXECUTABLE")]] if MAC else []),
               name="mento")

if MAC:
    app = BUNDLE(
        coll,
        name="Mento.app",
        icon=ICON,
        bundle_identifier="cc.mento.app",
        version=VERSION,
        info_plist={
            "CFBundleName": "Mento",
            "CFBundleDisplayName": "Mento",
            "CFBundleExecutable": "mento-tray",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSUIElement": True,  # a menu bar icon, no Dock icon
            "LSBackgroundOnly": False,  # PyInstaller sets it for a windowless program
            "LSMinimumSystemVersion": "14.0",  # MLX wheels
            "NSMicrophoneUsageDescription":
                "Mento records your meetings: your voice from the microphone, and the other "
                "participants from the system audio.",
            "NSAudioCaptureUsageDescription":
                "Mento records your meetings: the system audio is the voice of the other "
                "participants.",
        },
    )

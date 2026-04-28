# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for TEIPlayer.

Cross-platform: detects the host OS and resolves VLC + ffmpeg accordingly.
- Windows → onefile .exe with libvlc.dll/libvlccore.dll/plugins bundled
- macOS  → .app bundle with libvlc.dylib/libvlccore.dylib/plugins bundled
"""
import sys
from pathlib import Path

HERE = Path(SPECPATH)
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

# ── Platform-specific resource discovery ─────────────────────────────────────
if IS_WIN:
    VLC_DIR = Path(r"C:\Program Files\VideoLAN\VLC")
    libvlc_files = [
        (str(VLC_DIR / "libvlc.dll"),     "."),
        (str(VLC_DIR / "libvlccore.dll"), "."),
    ]
    plugins_src = VLC_DIR / "plugins"
    ffmpeg_name = "ffmpeg.exe"
    icon_path = str(HERE / "TEIPlayer.ico")
elif IS_MAC:
    VLC_DIR = Path("/Applications/VLC.app/Contents/MacOS")
    libvlc_files = [
        (str(VLC_DIR / "lib" / "libvlc.dylib"),     "."),
        (str(VLC_DIR / "lib" / "libvlccore.dylib"), "."),
    ]
    plugins_src = VLC_DIR / "plugins"
    ffmpeg_name = "ffmpeg"
    # PyInstaller can also accept .icns; .ico will fall back if needed.
    _icns = HERE / "TEIPlayer.icns"
    icon_path = str(_icns) if _icns.exists() else str(HERE / "TEIPlayer.ico")
else:
    raise SystemExit(f"Unsupported platform: {sys.platform}")

datas = [
    (str(HERE / "TEIFullWhiteWPurple.png"), "."),
    (str(HERE / "tei 2022Background.png"),  "."),
    (str(HERE / "cursor.png"),              "."),
    (str(HERE / "sampler.png"),             "."),
    (str(HERE / "football-player-detection.onnx"), "."),
    (str(HERE / "TEIPlayer.ico"),           "."),
    # VLC plugin tree — libvlc finds it via VLC_PLUGIN_PATH set in main.py.
    (str(plugins_src),                      "plugins"),
]

binaries = list(libvlc_files)

# ffmpeg is required for clip export. Bundle it if present; build still
# succeeds and the export feature surfaces a friendly error if it's not there.
_ffmpeg_path = HERE / ffmpeg_name
if _ffmpeg_path.exists():
    binaries.append((str(_ffmpeg_path), "."))

a = Analysis(
    ["main.py"],
    pathex=[str(HERE)],
    binaries=binaries,
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # None of these are used at runtime — they leak in transitively from
        # dev-only deps (ultralytics, pandas, etc.) and bloat the build.
        "matplotlib",
        "ultralytics",
        "torch",
        "torchvision",
        "pandas",
        "scipy",
        "tkinter",
        "IPython",
        "jupyter",
        "notebook",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

if IS_WIN:
    # Single-file .exe.
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name="TEIPlayer",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=False,
        icon=icon_path,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
else:
    # macOS: produce a .app bundle (onedir under the hood). Onefile on Mac is
    # painful because of codesigning + App Translocation; .app is native UX.
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="TEIPlayer",
        debug=False,
        strip=False,
        upx=False,
        console=False,
        icon=icon_path,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name="TEIPlayer",
    )
    app = BUNDLE(
        coll,
        name="TEIPlayer.app",
        icon=icon_path,
        bundle_identifier="com.teiplayer.app",
        info_plist={
            "CFBundleName": "TEIPlayer",
            "CFBundleDisplayName": "TEIPlayer",
            "CFBundleShortVersionString": "0.1.0",
            "CFBundleVersion": "0.1.0",
            "NSHighResolutionCapable": True,
        },
    )

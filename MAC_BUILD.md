# Building TEIPlayer on macOS

PyInstaller can only target the platform it runs on, so the Mac `.app`
bundle has to be produced from a Mac. This file is for whichever agent
picks up after the Windows-side handoff.

## Project state at handoff

- All Python is cross-platform; platform branches live in `paths.py` and
  the VLC bootstrap in `main.py`.
- `TEIPlayer.spec` already detects `sys.platform` and produces the right
  artefact: a single `.exe` on Windows, a `.app` bundle on macOS.
- Settings file lives in `~/Library/Application Support/TEIPlayer/`
  (handled by `paths.user_data_dir()`).
- Log file at `~/Library/Application Support/TEIPlayer/tei.log`.

## Prerequisites

1. **VLC.app** at `/Applications/VLC.app/`. The spec reads
   `libvlc.dylib`, `libvlccore.dylib`, and the `plugins/` tree from
   `Contents/MacOS/` inside the app bundle.
2. **Python 3.10+** (venv recommended).
3. A static Mac **`ffmpeg`** binary in the project root. Static builds:
   - <https://evermeet.cx/ffmpeg/> (universal)
   - or `brew install ffmpeg` then `cp $(which ffmpeg) ./ffmpeg`
   The build picks it up automatically if present; if missing, the export
   feature surfaces a friendly error at runtime instead of failing the build.

## Setup

```sh
git clone <repo-url> teiplayer
cd teiplayer

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## First-run sanity check (from source)

```sh
python main.py
```

Expected: window opens, you can drop an mp4 to play. If libvlc fails
to load, check that VLC.app is at the standard path; the bootstrap in
`main.py` adds `/Applications/VLC.app/Contents/MacOS/lib` and exports
`VLC_PLUGIN_PATH` at startup. **Note for Apple Silicon:** make sure VLC
and Python are the same arch — installing Python via `arm64` brew but
using the Intel VLC.app (or vice versa) will surface as a `dlopen` error.

## Build

```sh
pyinstaller --noconfirm --clean TEIPlayer.spec
open dist/TEIPlayer.app
```

`dist/TEIPlayer.app` is the deliverable.

## Likely Mac-specific issues

- **App Translocation**: macOS may run an unsigned `.app` from a
  randomised quarantine path on first launch, breaking any code that
  uses `Path(__file__).resolve().parent`. We already use `sys._MEIPASS`
  for assets and `~/Library/Application Support/...` for state, so this
  *should* be fine — but verify settings persist across runs.
- **Codesigning / Gatekeeper**: unsigned builds need a right-click → Open
  on first run, or `xattr -dr com.apple.quarantine TEIPlayer.app`. If
  you want `pip install`-style distribution, you'll need an Apple
  Developer ID and `codesign --deep --force --sign "Developer ID …"`.
- **HiDPI**: Qt6 handles retina automatically; just make sure the
  `Info.plist` has `NSHighResolutionCapable=True` (already set by spec).
- **onnxruntime provider**: on Apple Silicon, the default `onnxruntime`
  wheel uses CoreML. The detector logs the active provider as
  `tracker.worker: detector init OK; provider=...` — confirm this is
  `CoreMLExecutionProvider` (or `CPUExecutionProvider` if no Neural
  Engine). DirectML is Windows-only.
- **VLC arch mismatch on Apple Silicon**: see Setup section.

## What to fix on the Python side if you hit issues

- `paths.py` already handles `darwin` for `user_data_dir`.
- `main.py` already guards `os.add_dll_directory` with `hasattr`.
- The VLC plugin path block at the top of `main.py` runs unconditionally
  — works on Mac because plugin files are present at the expected
  bundled location after PyInstaller assembles them.

## Tracker model

`football-player-detection.onnx` ships in the repo (~45 MB). It runs the
same regardless of platform — only the inference provider changes.

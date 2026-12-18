# Build System & Troubleshooting Guide

This document details the build process for **SNES-SuperDragonsLairArcade**, including the tools used, the makefile structure, and common troubleshooting steps.

## Build System Overview

Build the ROM on Linux or WSL with GNU Make, g++, Python 3, NumPy and Pillow. The makefile installs the bundled WLA binaries in `build/bin` and compiles the bundled BRR audio encoder there.

> [!WARNING]
> **WLA-DX Version:** This project requires **WLA-DX 9.3** (wlalink 5.6). Pre-built binaries are included in `tools/wla-dx-9.5-svn/`. Version 9.4+ breaks the build due to changed branch reference handling that causes FIX_REFERENCES errors on code with long macro expansions.

Running `make clean` removes the build directory and generated include lists. It preserves extracted frames and audio under `data/chapters/`. Running `make` regenerates the event tables when the XML or prompt compiler changes.

### Core Tools
1.  **WLA-DX 9.3 (Assembler/Linker):**
    *   `wla-65816`: Assembler for the SNES 65816 CPU.
    *   `wla-spc700`: Assembler for the Sony SPC700 audio chip.
    *   `wlalink`: Linker that combines object files into the final ROM.
    *   **Important:** The SPC700 and 65816 assemblers share `.o` files in the same directory. You must `make clean` between building each target if switching between them manually.
2.  **Graphics Converters:**
    *   `superfamiconv`: High-performance C++ tool for converting PNGs to SNES tiles/palettes (~100x faster than gracon.py).
    *   `gracon.py`: Legacy Python-based converter. Slower but functional.
3.  **Asset Processors:**
    *   `animationWriter_sfc.py`: Wraps `superfamiconv` to process animation folders when building with `USE_SUPERFAMICONV=1`.
    *   `xmlsceneparser.py`: Converts DirkSimple XML scenes to assembly event scripts.
    *   `msu1blockwriter.py`: Packages video tile data for MSU-1.
4.  **MSU-1 Video Pipeline:**
    *   `generate_msu_data.py`: Orchestrates the full video conversion pipeline. Source video is Daphne `.m2v` segments (interlaced MPEG-2) in `data/laserdisc/DLCDROM/`, mapped via the framefile `data/laserdisc/framefile/dlcdrom.TXT`. **No intermediate MP4 or CUDA acceleration** — CPU-only ffmpeg decode with `yadif→fps→trim→setpts` filter chain for frame-accurate extraction from interlaced source.
    *   `tools/paths.py`: Shared path resolution module used by all Python scripts. Configurable via `project.conf` or environment variables — no hardcoded machine-specific paths.
    *   `lua_scene_exporter.py`: Exports DirkSimple game.lua scene data to XML events. Resolves frame timing for noseek sequences via timeout + action predecessor chains.
    *   `generate_segment_timing.py`: One-time tool to generate `data/segment_timing.json` from the Daphne framefile + ffprobe.
    *   `msu1blockwriter.py`: Packages tile/tilemap/palette data into the ~516 MB `.msu` file + per-chapter `.pcm` audio files.

## Daphne Video Source & MSU-1 Generation

The game's FMV comes from **Daphne laserdisc emulator** rip files — 204 `.m2v` video segments and paired `.ogg` audio segments. These are mapped by a framefile (`data/laserdisc/framefile/dlcdrom.TXT`) that associates laserdisc frame ranges with segment files.

### Prerequisites
- Daphne `.m2v` and `.ogg` segment files in `data/laserdisc/DLCDROM/` (see `data/laserdisc/README.md`)
- Daphne framefile at `data/laserdisc/framefile/dlcdrom.TXT`
- Segment timing data at `data/segment_timing.json` (generate once: `python3 tools/generate_segment_timing.py`)
- ffmpeg on PATH (or configured via `project.conf` — see `project.conf.example`), NumPy and Pillow

### Full Regeneration Pipeline
```bash
# From the project root under Linux or WSL, use the checked-in chapter XML.
make clean && make
python3 tools/generate_msu_data.py --clean --workers 8
```

The playable files go in `distribution/`. Exporting XML is only needed when updating events from Lua. The export command is `python3 tools/lua_scene_exporter.py --input data/game.lua --outfolder data/events`. It can overwrite XML edits.

### Re-encode existing frames

If `data/chapters/` already contains full-color `*.gfx_video.png` frames and chapter IDs, run this from the project root. Keep the existing PCM tracks. The command skips disc access and uses the existing audio.

```powershell
uv run --with Pillow --with numpy python tools/generate_msu_data.py --skip-extract --skip-audio --workers 8
```

The GUI equivalent is **All Scenes** with **Convert** and **Package** enabled and **Extract**, **Audio** and **Clean** unchecked. The new defaults are Tile-Aware, eight palettes, 512 tiles and no dithering. After conversion, use the new `distribution/SuperDragonsLairArcade.msu` with the rebuilt ROM and matching PCM tracks. If the PNGs are missing or were extracted as indexed-color images, use the full regeneration pipeline above.

The first run replaces old conversions. Later runs reuse a chapter only when the encoder version, quality settings, frame list, file sizes and modification times match and the output files are present with valid sizes. To force a conversion from existing RGB frames, add `--clean` **together with** `--skip-extract --skip-audio`. Changing the scale mode or aspect ratio requires fresh extraction.

### Playback checks

From the project root, run these tests with Python, NumPy, Pillow and tkinter. They use synthetic data and the source panels in `docs/images/`.

```bash
python3 -m unittest discover -s tools -p "test_*.py" -v
python3 -m unittest converter.test_event_prompts -v
```

For a linked ROM, keep its matching `.sym` file and generated chapter tables. The optional integration checks use these dependencies.

- [Snes9x](https://github.com/snes9xgit/snes9x/tree/e466fef5b122825090097eb78370638d554fd492) built with `make -C libretro`. The test opens a temporary MSU stream and silent tracks, selects each starting chapter in emulator RAM, then checks the on-screen sprites and button outcomes. It also checks all 160 rows, NTSC frame cadence and late moves across chapter boundaries.
- [py65](https://github.com/mnaberez/py65/tree/f85723378a852b62d2580aec2eb5d7bd5d4111f6) and [py65816](https://github.com/tmr4/py65816/tree/530658b4fd848c69bfb2065f8e9bb5e70ef5d2a9) on `PYTHONPATH`. The CPU test runs the linked playback routines with simulated MSU registers, delayed interrupts, stalled reads and rejected transfers.

```bash
python3 tools/check_snes_prompts.py /path/to/snes9x/libretro/snes9x_libretro.so
PYTHONPATH=/path/to/py65:/path/to/py65816 python3 tools/check_msu_runtime.py
```

### SD2SNES and FXPAK playback

The build draws the move strip from `tools/move_hud.py` and links its tiles, palettes and sprite layouts into the ROM. The test checks the strip above the video, including overlapping moves, countdown, feedback and pause. To check an upgrade, replace only the SFC in an existing game folder.

The ROM uses the same MSU frame format and chapter numbering. To isolate runtime changes, try the rebuilt ROM with the matching existing video and audio first. Then swap in the re-encoded MSU file. A missing or stalled audio track stays muted so video can continue. The ROM retries bad frame headers and reports persistent errors with a hexadecimal error code and program counter.

One SD2SNES user reported that 64 KiB clusters worked where 16 KiB clusters failed. The ROM has no cluster-size check. The emulator tests cannot verify a particular card or firmware. For a hardware report, include the whole error screen, scene, cartridge, firmware, card model and cluster size.

### Frame Extraction Details
Each `.m2v` segment is decoded with this ffmpeg filter chain (no seeking, no CUDA):
```
yadif,fps=24000/1001,trim=start=X:duration=Y,setpts=PTS-STARTPTS,scale=256:160
```
- **yadif**: Deinterlaces 29.97fps interlaced MPEG-2
- **fps=24000/1001**: Converts to 23.976fps (laserdisc rate) before trimming
- **trim**: Selects exact frame range (no `-ss` seeking for accuracy)
- Output is 256×160 RGB PNGs. Color reduction happens during SNES encoding.

### Frame Inspection
Open `data/chapters/{chapter_name}/*.gfx_video.png` or use the converter GUI. Previewing a frame or clip leaves the packaged conversion files untouched.

## The Makefile Explained

The `makefile` handles dependency tracking and tool invocation. Here are key variables and flags:

### Assembler Flags (`wla-65816`)
*   **`-o`**: Output object file.
*   **`-I` (Include Path):** WLA-DX searches for included files relative to the current directory. The makefile runs from the project root, so paths in `.include` directives should be relative to the root (e.g., `.include "src/config/config.inc"`).
    *   *Troubleshooting:* If you see "File not found", check if the path is relative to the project root.

### Linker Flags (`wlalink`)
*   **`-d`**: Discard unused symbols (helps reduce ROM size).
*   **`-s`**: Silent mode (reduces output clutter).
*   **`-r`**: Real SNES checksum calculation (fixes the header checksum).
*   **`-v`**: Verbose mode (useful for debugging linking errors).

## ROM Bank Reference

| ROM Banks | Size (Hex) | Size (Decimal) | Size (Display) |
|-----------|------------|----------------|----------------|
| 4         | 0x40000    | 262144         | 256 KB         |
| 8         | 0x80000    | 524288         | 512 KB         |
| **16**    | **0x100000** | **1048576**  | **1 MB**       |
| 32        | 0x200000   | 2097152        | 2 MB           |

The project uses 16 banks (1 MB), configured as HiROM+FastROM. ROM size byte in header = `0x0a`.

## Common Build Errors & Fixes

### 1. "Unknown Label" or "Symbol Not Found"
*   **Cause:** The assembler cannot find a label referenced in your code.
*   **Fix:**
    *   Ensure the label is exported (`.export`) if it's in a different file.
    *   Check for typos.
    *   Labels starting with `_` are LOCAL to the compilation unit — they cannot be referenced across `.o` files. Remove the `_` prefix for cross-file labels.
    *   If it's a generated event label (e.g., `T_CLSS_...`), the event name might be too long (see below).

### 2. "Symbol Name Too Long"
*   **Cause:** WLA-DX has a limit on symbol lengths (approx 30 chars).
*   **Fix:** Keep event names and labels short (under 13 chars for events).
    *   *Bad:* `Event.falling_platform_long_fell_to_death`
    *   *Good:* `Event.fall_plat_die`

### 3. "Redefinition of Symbol"
*   **Cause:** A label or struct is defined in multiple places.
*   **Fix:**
    *   Use include guards (`.ifndef MY_FILE_H ...`) in header files.
    *   **Do not** define `struct vars` in headers included by multiple files. Define them in `.65816` files instead.
    *   **`.def` cannot redefine** — a second `.def X Z` after `.def X Y` is silently ignored. Use `.redefine` or `.undefine`+`.define` for redefinition.

### 4. "Bank Overflow" or "Section too large"
*   **Cause:** You are trying to fit too much code/data into a single ROM bank (32KB or 64KB).
*   **Fix:** Move large data tables or code to a different bank using `.section ... superfree` or by adjusting the memory map in `src/config/memory.inc`.

### 5. "Out of section numbers"
*   **Cause:** WLA-DX has a maximum of ~512 sections per compilation unit.
*   **Fix:** Combine data into fewer, larger sections (e.g., one `superfree` section for all chapter data instead of one per chapter).

### 6. "Too large distance" (branch out of range)
*   **Cause:** A conditional branch (`beq`, `bne`, etc.) exceeds the 127-byte limit. Commonly happens when NEW/CALL macros expand to many bytes between the branch and its target.
*   **Fix:** Replace `beq far_target` with `bne _skip / jmp far_target / _skip:`. Use named labels instead of anonymous `+`/`++` labels for clarity — `+`, `++`, `+++` are distinct tiers in WLA-DX.

### 7. "FIX_REFERENCES" errors at link time
*   **Cause:** Usually a `_` prefixed label being referenced across compilation units (local scope), or using WLA-DX 9.4+ (changed branch reference semantics).
*   **Fix:** Remove `_` prefix from cross-file labels. Ensure you are using WLA-DX 9.3.

### 8. "Make: *** No rule to make target..."
*   **Cause:** `make` cannot find a source file required to build a target.
*   **Fix:**
    *   Check if you deleted or renamed a file.
    *   Run `make clean` to remove stale dependency files.

## Build Warnings That Are Normal
*   `DIRECTIVE_ERROR` about redefined `__init`/`__play`/`__kill` — from CLASS macro in event files.
*   `DISCARD` messages — unused event sections stripped by the `-d` linker flag.
*   If the cartridge checksum fails, rebuild from a clean checkout. WLA writes the checksum into the HiROM header.

## Debugging Tips
*   **Verbose Build:** Run `make -d` to see exactly why make is rebuilding a target.
*   **Linker File:** Check `build/lnk/linkobjs.lst` to see exactly which object files are being linked.
*   **Map File:** WLA-DX can generate a map file (add `-M` to flags) to see where symbols are placed in memory.
*   **Symbol Table:** After each build, `build/SuperDragonsLairArcade.sym` contains all symbol addresses.

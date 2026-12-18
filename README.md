# Super Dragon's Lair Arcade (SNES)

**Super Dragon's Lair Arcade** is a full-motion-video (FMV) game for the Super Nintendo Entertainment System, built on the [Super Road Blaster](https://github.com/snesdev0815/SNES-SuperRoadBlaster) engine by snesdev0815. It runs on real NTSC SNES hardware with MSU-1 audio/video on SD2SNES/FXPAK Pro.

This is a faithful recreation of the 1983 arcade classic — the legendary laserdisc adventure, now on your SNES, complete with authentic packaging and documentation that would feel right at home on a store shelf in 1993.

## Download the ROM

[**Download SuperDragonsLairArcade.sfc**](https://github.com/astrobleem/SNES-SuperDragonsLairArcade/releases/download/rom-v0.3/SuperDragonsLairArcade.sfc) · [Release notes](https://github.com/astrobleem/SNES-SuperDragonsLairArcade/releases/tag/rom-v0.3)

Replace `SuperDragonsLairArcade.sfc` in your existing game folder. Keep the same MSU file, PCM tracks and saves. The move display is drawn by the ROM, so there is no video conversion step.

The strip above the movie shows the room, lives, score and next move. Match the D-pad arrow or use a face button for the sword. When two moves appear together, either one works. The bars shrink toward the center as the input window closes. **GOOD** and **MISS** show the result.

## Gameplay

[![Watch the trailer on YouTube](https://img.youtube.com/vi/5phvZVlBUNw/0.jpg)](https://youtu.be/5phvZVlBUNw)

**[Watch the trailer on YouTube](https://youtu.be/5phvZVlBUNw)**

![Gameplay Preview](SomeGamePlay.gif)

The trailer and GIF show the earlier on-screen arrows.

## What's in the Box

- **User Manual** - Complete 4-page instruction booklet with story, controls, and survival guide
- **Sticker Sheet** - Dragon's Lair themed stickers
- **Upcoming Releases Preview** - Sneak peek at future titles

> [!NOTE]
> All schwag materials are available in the [`schwag/`](schwag) directory for your enjoyment and nostalgia.

## Features

### Engine (inherited from Super Road Blaster)
- Written purely in 65816 assembly with a custom object-oriented framework
- Dynamic allocation of work RAM, video RAM, color palettes, and DMA channels
- MSU-1 full-motion video playback at 23.976 fps with per-chapter audio tracks
- SPC700 audio engine with BRR sample playback
- Script system for cooperative game flow scheduling

### Dragon's Lair Arcade
- **518 chapter definitions** including alternate rooms and reversed scenes
- **3 game modes** — Arcade Mode (13 randomized scenes + dragon finale), Boss Rush (5 boss encounters on loop), Oops, All Traps! (7 environmental hazard scenes on loop)
- **Randomized scene order** — each playthrough shuffles scenes so no two runs are the same
- **Full menu system** — Arcade Mode, Boss Rush, Oops All Traps!, Options (High Scores, Sound Test, Scene Select)
- **Scene select** — jump to any of the 29 scenes directly from the title screen
- **Attract mode** — automated demo playback after 60 seconds idle on the title screen
- **Credit/coin system** — SELECT inserts credits during gameplay, continue screen on game over with countdown timer
- **Pause menu overlay** — shows scene name, score, lives, credits, chapter, and current video frame
- **40+ event classes** for gameplay — directions, sequences, checkpoints, room transitions, cutscenes, plus scene-specific events (rolling balls, tentacle room, flying horse, giddy goons, and more)

## What You Get

- **All 29 scenes fully playable** across 3 game modes with randomized scene order per playthrough
- **Playback tests** — [run the prompt, frame and storage checks](BUILD.md#playback-checks) with synthetic media
- **Hardware target** — NTSC SNES with SD2SNES / FXPAK Pro
- **Complete boot-to-gameplay loop** — Boot, MSU-1 init, losers screen, logo intro, title screen, gameplay

## Building

The project builds under Linux/WSL using `make` and a Python 3 toolchain. The assembler (WLA-DX 9.3) comes pre-built in the repo.

```bash
# Standard build (assembles the ROM in ~2-3 minutes)
make clean && make
```

Use the rebuilt `SuperDragonsLairArcade.sfc` with matching MSU and PCM files for the timing, controller, display and storage fixes. The new encoder can only change colors and tile detail when you [rebuild the MSU video](BUILD.md#re-encode-existing-frames). You can reuse full-color frames and existing audio.

For full build instructions, prerequisites, video pipeline details, and troubleshooting, see **[`BUILD.md`](BUILD.md)**.

### Converter GUI

A tkinter-based GUI (`converter/gui.py`) provides a visual interface for the entire MSU-1 video pipeline, real-time quality tuning, and an interactive event timeline editor. Double-click `converter/GenerateMSUData.bat` to launch — it auto-installs dependencies via [uv](https://docs.astral.sh/uv/).

![Converter GUI](converter/datagen.png)

```bash
# Or launch manually:
python converter/gui.py
```

**Video Pipeline:**
- **Scene and chapter browser** — browse all 40 source scenes, including reversed rooms, and preview extracted frames
- **Side-by-side preview** — source frame alongside the SNES 4BPP tile reconstruction, updated live as you adjust settings
- **Frame scrubber** — drag to navigate through chapter frames, or use arrow keys for single-frame stepping
- **Quality controls** — dithering method (none / Floyd-Steinberg / ordered Bayer), palette count (1-8 sub-palettes), max tile count, grayscale mode, shared palette (per-chapter temporal stability), and palette optimization method (K-Means or Tile-Aware)
- **Segment presets** — preview different quality settings while scrubbing a chapter. Generate applies the current controls to all selected scenes.
- **Segment save/load** — export segment layouts to JSON files and reload them later
- **Animated clip preview** — render and play back ~2 seconds of converted frames to see how settings look in motion
- **Full pipeline execution** — run extraction, audio conversion, tile conversion, and .msu packaging with progress tracking and ETA

**Event Timeline Editor:**
- **Multi-track timeline** — each direction event (left, right, up, down, action) is drawn on its own horizontal lane, color-coded by direction, so overlapping events are always visible and individually selectable
- **Drag to move and resize** — click and drag an event bar to reposition it in time; drag the edges to adjust the start or end frame. Arrow overlay on the source preview updates in real time
- **Right-click context menu** — add new events at any position, delete events, change direction, check prompt visibility, or set the target chapter. The editor and ROM compiler use the same rules for fatal destinations and overlapping moves
- **Save XML** — write edited events back to `data/events/*.xml`, preserving chapter settings and non-direction events (checkpoints, room transitions). Round-trips frame positions back to absolute timestamps
- **Export Lua** — generate DirkSimple `game.lua` format for the current chapter in a copy-to-clipboard dialog, making it easy to contribute timing fixes upstream
- **Dirty state tracking** — modified indicator with save prompts on chapter switch and window close, so you never lose edits accidentally

### Tile-Aware Palette Optimization

The converter defaults to **Tile-Aware, 8 palettes, 512 tiles, no dithering**. It measures each tile against the colors the SNES will actually display. Each palette has 15 opaque colors plus the reserved transparent slot. Reusing a tile horizontally or vertically flipped saves space without losing detail. When the image still exceeds 512 tiles, the encoder compares replacements to the original RGB pixels at every position that uses the pattern.

For shots with a mostly static background, try **Shared Palette** to reduce flicker. The converter samples up to 20 frames across the chapter. A chapter with several different lighting conditions may benefit from the default per-frame palettes. Ordered and Floyd–Steinberg dithering remain available for gradients.

[Rebuild the video from existing frames](BUILD.md#re-encode-existing-frames) to apply these changes. An existing `.msu` keeps its old picture until you regenerate it.

The following comparisons show earlier versions of the encoder. The left panel of each image supplies the original RGB pixels for the video quality tests.

**Throne Room** — Source | K-Means 384 tiles | Earlier Tile-Aware 512 tiles

![Throne Room comparison](docs/images/palette_comparison_thrn_enter_room.png)

**Snake Room** — dramatic reduction in color banding and palette artifacts:

![Snake Room comparison](docs/images/palette_comparison_snkr_enter_room.png)

**Giddy Goons** — improved color fidelity in stone textures and shadows:

![Giddy Goons comparison](docs/images/palette_comparison_gg_enter_room.png)

Select the palette method in the converter GUI or pass `--palette-method tileaware` on the CLI.

## How It Works

The game is written in 65816 assembly with an abstraction layer inspired by object-oriented programming. Almost everything — textlayers, sound, scores, sprites, keypress events — is an object that gets created, updated each frame, and destroyed when no longer needed. Resources like VRAM, palettes, and DMA channels are allocated dynamically.

The game flow is driven by **scripts** — cooperative routines that control what happens on screen. Each of the 29 scenes is made up of **chapters** (short video segments with timed events). When the player presses the right direction at the right moment, the game transitions to the next chapter. Miss, and Dirk meets a gruesome end.

```
Boot → MSU-1 init → losers screen → logo intro → title screen
  → level select → first chapter → [player input] → next chapter → ... → scene complete → next scene
```

The ROM compiles event timing and outcomes from `data/events/`. It hides prompts that lead to a death animation and shows alternatives when their input windows only partly overlap. A late move can skip repeated footage in the next chapter only up to the first visible prompt. The original input windows and destinations stay in the event table.

### Source Layout
- `src/` — all 65816 assembly source (core engine, objects, scripts)
- `data/events/` — 518 XML chapter definitions with timing and event data
- `data/chapters/` — generated assembly from the XML files
- `tools/` — Python utilities for video pipeline, graphics conversion, and XML parsing
- `schwag/` — print-ready packaging materials (manual, stickers, cards, etc.)

## Documentation

- **[`BUILD.md`](BUILD.md)** — Build instructions, troubleshooting, and ROM bank reference
- **[`QUICKREF.md`](QUICKREF.md)** — Quick reference card for common commands
- [`converter/`](converter/) — MSU converter GUI with preview, quality tuning, and interactive event timeline editor
- [`src/README.md`](src/README.md) — Script flow and engine architecture
- [`tools/README.md`](tools/README.md) — Asset pipeline tools and MSU-1 video generation
- [`data/events/README.md`](data/events/README.md) — Chapter XML reference
- [`data/sounds/README.md`](data/sounds/README.md) — Sound system and asset documentation
- [`data/backgrounds/README.md`](data/backgrounds/README.md) — Background asset status
- [`data/chapter_event_inventory.md`](data/chapter_event_inventory.md) — Event coverage tracking

## Hardware Targets

- NTSC Super Nintendo with SD2SNES / FXPAK Pro (MSU-1 required for video playback)
- Also runs in Mesen 2, SNES9x, and bsnes for development and testing

## Credits

- **Engine:** [Super Road Blaster](https://github.com/snesdev0815/SNES-SuperRoadBlaster) by snesdev0815 — the 65816 OOP framework, MSU-1 video playback, SPC700 audio engine, and core infrastructure that makes this project possible
- **Game Data:** Dragon's Lair chapter timing and event data derived from [DirkSimple](https://github.com/icculus/DirkSimple) by icculus

## License

This project includes no commercial Dragon's Lair assets. All extracted assets must be supplied by the user. This repository contains engine code and converter tools only.

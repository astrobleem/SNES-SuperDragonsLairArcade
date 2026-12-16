#!/usr/bin/env python3
"""
Build MSU-1 video from Daphne .m2v segments or cached RGB frames.

Each 256x160 frame has 640 tile positions. Fit eight 4bpp sub-palettes,
then reduce to at most 512 stored patterns for the two SNES DMA transfers.
The .msu format, chapter timing and audio are unchanged.

Usage (from project root, in WSL or Windows):
  python3 tools/generate_msu_data.py [--workers N] [--chapter NAME] [--skip-extract] [--skip-convert] [--skip-package]
"""

import os
import sys

# Each worker scores many small matrices. Keep BLAS single-threaded to avoid
# oversubscription and the corrupted tilemaps seen with concurrent BLAS pools.
os.environ['OPENBLAS_NUM_THREADS'] = '1'
os.environ['MKL_NUM_THREADS'] = '1'
os.environ['OMP_NUM_THREADS'] = '1'

import xml.dom.minidom
import subprocess
import concurrent.futures
import time
import glob
import argparse
import shutil
import struct
import json
from pathlib import Path
import numpy as np
from PIL import Image
from tiledpalettequant import (RGB_WEIGHTS, color_distances, fit_tile_palettes,
                               map_tiles, palette_colors)

# ---------- Configuration ----------
from paths import PROJECT_ROOT, BUILD_DIR, TOOLS_DIR, DISTRIBUTION, DAPHNE_FRAMEFILE, DAPHNE_CONTENT, FFMPEG

PROJECT_DIR = str(PROJECT_ROOT)
EVENTS_DIR = os.path.join(PROJECT_DIR, 'data', 'events')
CHAPTERS_DIR = os.path.join(PROJECT_DIR, 'data', 'chapters')
MSU_WRITER = os.path.join(str(TOOLS_DIR), 'msu1blockwriter.py')
DRAGON_ROAR_PCM = os.path.join(PROJECT_DIR, 'data', 'sounds', 'SuperDragonsLairArcade-900.pcm')

FPS = 24  # MSU-1 playback fps (msu1blockwriter uses integer)
SOURCE_FPS = 23.9777  # Source video fps for frame number calculation
BPP = 4
PALETTES = 8
MAX_COLORS = PALETTES * (2 ** BPP)  # 8 * 16 = 128 (8 sub-palettes for color fidelity)
MAX_TILES = 512  # VRAM tile buffer: 512 tiles at 4BPP (32 bytes/tile) = $4000 bytes
FRAME_WIDTH = 256
FRAME_HEIGHT = 160
TILEMAP_TARGET_SIZE = 1280  # 32x20 tiles * 2 bytes per entry

# Dithering method constants
DITHER_NONE = 'none'
DITHER_FLOYD_STEINBERG = 'floyd-steinberg'
DITHER_ORDERED = 'ordered'
DEFAULT_DITHER = DITHER_NONE

# 4x4 Bayer threshold matrix normalized to BGR555 quantization step (~+-4.1 in RGB-255 space)
_BAYER_4x4 = np.array([
    [ 0,  8,  2, 10],
    [12,  4, 14,  6],
    [ 3, 11,  1,  9],
    [15,  7, 13,  5],
], dtype=np.float32)
_BAYER_4x4_SCALED = ((_BAYER_4x4 + 0.5) / 16.0 - 0.5) * (255.0 / 31.0)

# Scale mode constants for frame extraction
SCALE_STRETCH = 'stretch'
SCALE_FIT = 'fit'
SCALE_CROP = 'crop'

# Scene name -> chapter prefix mapping (29 scenes)
SCENE_PREFIXES = {
    'introduction': 'intr_',
    'vestibule': 'vest_',
    'snake_room': 'snkr_',
    'bower': 'bowr_',
    'fire_room': 'firm_',
    'throne_room': 'thrn_',
    'tilting_room': 'tltr_',
    'tentacle_room': 'tntr_',
    'wind_room': 'wndr_',
    'giddy_goons': 'gg_',
    'catwalk_bats': 'cwbt_',
    'mudmen': 'mudm_',
    'rolling_balls': 'rbal_',
    'underground_river': 'ugr_',
    'flaming_ropes': 'flrp_',
    'flying_horse': 'fh_',
    'bubbling_cauldron': 'bcld_',
    'giant_bat': 'gbat_',
    'crypt_creeps': 'cc_',
    'alice_room': 'alrm_',
    'robot_knight': 'rk_',
    'smithee': 'sm_',
    'smithee_reversed': 'smr_',
    'grim_reaper': 'gr_',
    'yellow_brick_road': 'ybr_',
    'black_knight': 'bknt_',
    'lizard_king': 'lzkg_',
    'the_dragons_lair': 'tdl_',
    'attract_mode': 'atmd_',
}
AUDIO_SAMPLE_RATE = 44100
AUDIO_CHANNELS = 2
MSU1_AUDIO_HEADER = b"MSU1" + struct.pack('<I', 0)  # "MSU1" + loop point (0 = no loop)

OUTPUT_MSU = os.path.join(str(BUILD_DIR), 'SuperDragonsLairArcade.msu')
FINAL_MSU_PATH = os.path.join(str(DISTRIBUTION), 'SuperDragonsLairArcade.msu')

DEFAULT_FRAMEFILE = str(DAPHNE_FRAMEFILE)
DEFAULT_CONTENT_ROOT = str(DAPHNE_CONTENT)

# ---------- Path conversion ----------
_is_wsl = None
def is_wsl():
    global _is_wsl
    if _is_wsl is None:
        try:
            with open('/proc/version', 'r') as f:
                _is_wsl = 'microsoft' in f.read().lower()
        except FileNotFoundError:
            _is_wsl = False
    return _is_wsl

def to_win_path(path):
    """Convert WSL path to Windows path for Windows executables."""
    if not is_wsl():
        return path
    path = os.path.abspath(path)
    if path.startswith('/mnt/'):
        parts = path[5:]
        drive = parts[0].upper()
        rest = parts[1:]
        return drive + ':' + rest.replace('/', '\\')
    return path

# ---------- Daphne Framefile ----------
def parse_framefile(framefile_path, content_root=None):
    """Parse Daphne framefile into sorted list of segment entries.

    Each entry: {frame, m2v_path, ogg_path, filename}
    The framefile format is: first line = relative content dir, then frame<tab>filename per line.
    """
    segments = []
    with open(framefile_path) as f:
        lines = f.readlines()

    if not content_root:
        # First line is relative path to content directory (may use backslashes)
        framefile_dir = os.path.dirname(os.path.abspath(framefile_path))
        relative_dir = lines[0].strip().replace('\\', '/')
        content_root = os.path.normpath(os.path.join(framefile_dir, relative_dir))

    for line in lines[1:]:
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        frame = int(parts[0])
        filename = parts[1].strip()

        m2v_path = os.path.join(content_root, filename)
        ogg_path = m2v_path.replace('.m2v', '.ogg')

        segments.append({
            'frame': frame,
            'm2v_path': m2v_path,
            'ogg_path': ogg_path,
            'filename': filename,
        })

    return sorted(segments, key=lambda s: s['frame'])


def find_segment(segments, target_frame):
    """Find the segment containing target_frame via binary search.

    Returns (segment_dict, offset_seconds) or (None, 0).
    offset_seconds is the time offset from the segment's start frame.
    """
    lo, hi = 0, len(segments) - 1
    result = None
    while lo <= hi:
        mid = (lo + hi) // 2
        if segments[mid]['frame'] <= target_frame:
            result = mid
            lo = mid + 1
        else:
            hi = mid - 1
    if result is not None:
        seg = segments[result]
        offset_seconds = (target_frame - seg['frame']) / 23.976
        return seg, offset_seconds
    return None, 0


# ---------- XML Parsing ----------
def parse_time(element):
    return (int(element.getAttribute('min')) * 60 * 1000 +
            int(element.getAttribute('second')) * 1000 +
            int(element.getAttribute('ms')))

def parse_chapter_xml(xml_path):
    with open(xml_path, 'rb') as f:
        dom = xml.dom.minidom.parseString(f.read())
    chapter = dom.getElementsByTagName('chapter')[0]
    # Get the chapter's own timeline (not nested event timelines)
    timeline = [t for t in chapter.getElementsByTagName('timeline')
                if t.parentNode == chapter][0]
    timestart_el = timeline.getElementsByTagName('timestart')[0]
    timestart = parse_time(timestart_el)
    timeend = parse_time(timeline.getElementsByTagName('timeend')[0])

    # Read optional laserdisc frame attribute
    start_frame = None
    if timestart_el.hasAttribute('frame'):
        start_frame = int(timestart_el.getAttribute('frame'))

    return {
        'name': chapter.getAttribute('name'),
        'timestart_ms': timestart,
        'timeend_ms': timeend,
        'duration_ms': max(0, timeend - timestart),
        'start_frame': start_frame,
    }

# ---------- Frame Extraction ----------
def format_time(ms):
    return "%02d:%02d:%02d.%03d" % (0, ms // 60000, (ms % 60000) // 1000, ms % 1000)

def get_ffmpeg():
    """Return (exe_path, needs_win_paths, has_cuda).

    Uses the FFMPEG path from paths.py (configurable via project.conf or
    FFMPEG env var). If the resolved path is a Windows executable accessed
    from WSL, needs_win_paths is True.
    """
    ffmpeg_path = FFMPEG
    needs_win = is_wsl() and (ffmpeg_path.endswith('.exe') or '\\' in ffmpeg_path)
    has_cuda = ffmpeg_path != "ffmpeg" and os.path.exists(ffmpeg_path)
    return ffmpeg_path, needs_win, has_cuda

def _build_scale_filter(width, height, scale_mode, aspect_ratio=None):
    """Build ffmpeg video filter chain for scaling to the target resolution.

    Returns a list of ffmpeg filter strings (to be comma-joined into a -vf chain).

    Scale modes:
      stretch: scale=W:H (forces exact dimensions, may distort)
      fit:     scale to fit inside WxH, pad with black bars
      crop:    scale to cover WxH, center-crop overflow
    """
    filters = []

    # Aspect ratio override (pre-scale) — only meaningful for fit/crop
    if aspect_ratio and scale_mode != SCALE_STRETCH:
        ar = aspect_ratio.replace('/', ':')
        ar_w, ar_h = ar.split(':')
        filters.append(f'scale=trunc(ih*{ar_w}/{ar_h}/2)*2:ih')
        filters.append('setsar=1')

    if scale_mode == SCALE_FIT:
        filters.append(f'scale={width}:{height}:force_original_aspect_ratio=decrease')
        filters.append(f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black')
    elif scale_mode == SCALE_CROP:
        filters.append(f'scale={width}:{height}:force_original_aspect_ratio=increase')
        filters.append(f'crop={width}:{height}')
    else:
        # stretch (default)
        filters.append(f'scale={width}:{height}')

    return filters


def extract_chapter_frames_from_segment(chapter_info, chapter_dir, segments,
                                        scale_mode=SCALE_STRETCH,
                                        aspect_ratio=None):
    """Extract video frames directly from a Daphne .m2v segment.

    Uses CPU-only decode with yadif deinterlace, fps conversion via filter,
    and trim filter for frame-accurate extraction (no -ss seeking).

    Returns frame count on success, 0 if skipped, or -1 on error.
    """
    if chapter_info['duration_ms'] <= 0:
        return 0

    start_frame = chapter_info.get('start_frame')
    if start_frame is None:
        return 0  # No frame info, skip

    seg, offset_seconds = find_segment(segments, start_frame)
    if seg is None:
        return 0

    m2v_path = seg['m2v_path']
    if not os.path.exists(m2v_path):
        return 0

    duration_s = chapter_info['duration_ms'] / 1000.0

    ffmpeg_path, needs_win_paths, _ = get_ffmpeg()

    if needs_win_paths:
        out_pattern = to_win_path(os.path.join(chapter_dir, "video_%06d.gfx_video.png"))
        video_path = to_win_path(m2v_path)
    else:
        out_pattern = os.path.join(chapter_dir, "video_%06d.gfx_video.png")
        video_path = m2v_path

    # Filter chain: yadif deinterlace (29.97i -> progressive) -> fps conversion
    # to 23.976 -> trim to target range -> reset PTS -> scale
    # Output full-color 24-bit RGB PNGs (palette optimization done in Python)
    # No CUDA, no -ss seeking — CPU decode from start, trim handles offset
    scale_filters = _build_scale_filter(FRAME_WIDTH, FRAME_HEIGHT,
                                        scale_mode, aspect_ratio)
    filter_str = (
        f'yadif,fps=24000/1001,'
        f'trim=start={offset_seconds:.6f}:duration={duration_s:.6f},'
        f'setpts=PTS-STARTPTS,'
        + ','.join(scale_filters)
    )

    cmd = [
        ffmpeg_path, '-y',
        '-i', video_path,
        '-vf', filter_str,
        '-pix_fmt', 'rgb24',
        '-f', 'image2',
        out_pattern
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if result.returncode != 0:
            print(f"    ffmpeg error: {result.stderr[-200:] if result.stderr else 'unknown'}")
            return -1
    except subprocess.TimeoutExpired:
        return -1

    return len(glob.glob(os.path.join(chapter_dir, "video_*.gfx_video.png")))


# ---------- Audio Extraction ----------
def extract_chapter_audio_from_segment(chapter_info, chapter_dir, segments):
    """Extract audio from a Daphne .ogg segment.

    Returns True on success, or False on error/skip.
    """
    if chapter_info['duration_ms'] <= 0:
        return False

    start_frame = chapter_info.get('start_frame')
    if start_frame is None:
        return False

    seg, offset_seconds = find_segment(segments, start_frame)
    if seg is None:
        return False

    ogg_path = seg['ogg_path']
    if not os.path.exists(ogg_path):
        return False

    dur = format_time(chapter_info['duration_ms'])

    ffmpeg_path, needs_win_paths, _ = get_ffmpeg()

    if needs_win_paths:
        audio_path = to_win_path(ogg_path)
    else:
        audio_path = ogg_path

    raw_audio_path = os.path.join(chapter_dir, "sfx_video.raw")
    pcm_output_path = os.path.join(chapter_dir, "sfx_video.pcm")

    if needs_win_paths:
        raw_out = to_win_path(raw_audio_path)
    else:
        raw_out = raw_audio_path

    # Double-seeking for .ogg
    pre_seek_s = max(0, offset_seconds - 5)
    precise_offset_s = offset_seconds - pre_seek_s

    cmd = [
        ffmpeg_path, '-y',
        '-ss', f'{pre_seek_s:.3f}',
        '-i', audio_path,
        '-ss', f'{precise_offset_s:.3f}',
        '-t', dur,
        '-vn',
        '-ar', str(AUDIO_SAMPLE_RATE),
        '-ac', str(AUDIO_CHANNELS),
        '-f', 's16le',
        '-acodec', 'pcm_s16le',
        raw_out
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            return False
    except subprocess.TimeoutExpired:
        return False

    try:
        with open(raw_audio_path, 'rb') as f:
            raw_pcm = f.read()
        with open(pcm_output_path, 'wb') as f:
            f.write(MSU1_AUDIO_HEADER)
            f.write(raw_pcm)
        os.remove(raw_audio_path)
        return True
    except IOError:
        return False


# ---------- Tile Conversion ----------
def pad_tilemap(tilemap_file):
    """Pad tilemap to 32x20 (1280 bytes) for SNES compatibility."""
    with open(tilemap_file, 'rb') as f:
        data = f.read()
    if len(data) < TILEMAP_TARGET_SIZE:
        with open(tilemap_file, 'wb') as f:
            f.write(data)
            f.write(b'\x00' * (TILEMAP_TARGET_SIZE - len(data)))

def read_snes_palette(palette_file):
    """Read a SNES BGR555 palette file as an (N, 3) float32 RGB array.

    SNES color format: 0BBBBBGG GGGRRRRR (little-endian 16-bit)
    Returns RGB values scaled to 0.0-255.0 for distance computation.
    """
    with open(palette_file, 'rb') as f:
        data = f.read()
    num_colors = len(data) // 2
    palette = np.zeros((max(16, num_colors), 3), dtype=np.float32)
    for i in range(num_colors):
        bgr555 = struct.unpack_from('<H', data, i * 2)[0]
        palette[i, 0] = (bgr555 & 0x1F) * (255.0 / 31.0)         # R
        palette[i, 1] = ((bgr555 >> 5) & 0x1F) * (255.0 / 31.0)  # G
        palette[i, 2] = ((bgr555 >> 10) & 0x1F) * (255.0 / 31.0) # B
    return palette


def rgb_to_bgr555(r, g, b):
    """Convert 8-bit RGB to SNES BGR555 (16-bit value)."""
    r5 = int(round(r * 31.0 / 255.0)) & 0x1F
    g5 = int(round(g * 31.0 / 255.0)) & 0x1F
    b5 = int(round(b * 31.0 / 255.0)) & 0x1F
    return r5 | (g5 << 5) | (b5 << 10)


def bgr555_to_rgb_float(bgr555):
    """Convert BGR555 to (R, G, B) as floats in 0-255 range."""
    r = (bgr555 & 0x1F) * (255.0 / 31.0)
    g = ((bgr555 >> 5) & 0x1F) * (255.0 / 31.0)
    b = ((bgr555 >> 10) & 0x1F) * (255.0 / 31.0)
    return (r, g, b)


def simple_kmeans(data, k, max_iter=20):
    """K-means++ clustering on (N, D) float32 array. Returns (labels, centers)."""
    N = data.shape[0]
    if N <= k:
        labels = np.arange(N, dtype=np.int32)
        centers = data.copy()
        # Pad with duplicates if fewer points than clusters
        if N < k:
            centers = np.vstack([centers, np.tile(centers[0], (k - N, 1))])
            labels = np.arange(N, dtype=np.int32)
        return labels, centers

    rng = np.random.RandomState(42)

    # K-means++ initialization
    centers = np.empty((k, data.shape[1]), dtype=data.dtype)
    idx = rng.randint(N)
    centers[0] = data[idx]

    for c in range(1, k):
        dists = np.min(np.sum((data[:, None, :] - centers[None, :c, :]) ** 2, axis=2), axis=1)
        total = dists.sum()
        if total == 0:
            # All points identical — pick random
            idx = rng.randint(N)
        else:
            probs = dists / total
            probs /= probs.sum()  # renormalize for float rounding
            idx = rng.choice(N, p=probs)
        centers[c] = data[idx]

    for _ in range(max_iter):
        dists = np.sum((data[:, None, :] - centers[None, :, :]) ** 2, axis=2)
        labels = np.argmin(dists, axis=1).astype(np.int32)

        new_centers = np.empty_like(centers)
        for c in range(k):
            mask = labels == c
            if mask.any():
                new_centers[c] = data[mask].mean(axis=0)
            else:
                new_centers[c] = centers[c]

        if np.allclose(new_centers, centers):
            break
        centers = new_centers

    return labels, centers


def _load_rgb(png_path, grayscale):
    with Image.open(png_path) as image:
        if grayscale:
            image = image.convert('L')
        return np.array(image.convert('RGB'), dtype=np.float32)


def _rgb_tiles(rgb):
    """Keep fractional precision until palette entries are written to CGRAM."""
    h, w = rgb.shape[:2]
    if h % 8 or w % 8:
        raise ValueError(f'Frame size {w}x{h} is not aligned to 8x8 tiles')
    tiles = rgb.reshape(h // 8, 8, w // 8, 8, 3).transpose(0, 2, 1, 3, 4)
    return tiles.reshape(-1, 64, 3) * (31.0 / 255.0)


def _fit_palettes(tiles, num_palettes, method):
    labels = None
    if method == 'kmeans':
        labels, _ = simple_kmeans(tiles.mean(axis=1), num_palettes)
    elif method != 'tileaware':
        raise ValueError(f'Unknown palette method {method}')
    return fit_tile_palettes(tiles, num_palettes, initial_labels=labels)


def compute_shared_palette(png_paths, num_palettes=PALETTES, grayscale=False,
                           palette_method='kmeans'):
    """Learn one set of colors from the sampled frames, retaining pixel counts."""
    tiles = np.concatenate([_rgb_tiles(_load_rgb(path, grayscale)) for path in png_paths])
    return _fit_palettes(tiles, num_palettes, palette_method)


def compute_shared_palette_tileaware(png_paths, num_palettes=PALETTES, grayscale=False):
    return compute_shared_palette(png_paths, num_palettes, grayscale, 'tileaware')


def _floyd_steinberg(rgb, labels, palettes):
    """Diffuse within palette boundaries. Limit residuals from out-of-gamut colors."""
    height, width = rgb.shape[:2]
    pixels = rgb * (31.0 / 255.0)
    colors = palette_colors(palettes)
    output = np.empty((height, width), dtype=np.uint8)
    pal_map = labels.repeat(8, axis=0).repeat(8, axis=1)
    # Each of the four diffusion destinations has a larger x + 2*y. Pixels on
    # the same diagonal can therefore be processed together without races.
    for diagonal in range(width + 2 * (height - 1)):
        y = np.arange(max(0, (diagonal - width + 2) // 2), min(height, diagonal // 2 + 1))
        x = diagonal - 2 * y
        p = pal_map[y, x]
        candidates = colors[p]
        delta = pixels[y, x, None, :] - candidates
        nearest = np.sum(delta * delta * RGB_WEIGHTS, axis=2).argmin(axis=1)
        output[y, x] = nearest + 1
        # Otherwise one missing hue can cause a long trail of unrelated dots.
        error = delta[np.arange(len(x)), nearest].clip(-1.5, 1.5)
        for dx, dy, weight in ((1, 0, 7), (-1, 1, 3), (0, 1, 5), (1, 1, 1)):
            xx, yy = x + dx, y + dy
            valid = (xx >= 0) & (xx < width) & (yy < height)
            same = pal_map[yy[valid], xx[valid]] == p[valid]
            destinations = np.flatnonzero(valid)[same]
            pixels[yy[destinations], xx[destinations]] += error[destinations] * (weight / 16.0)
    return output


def _map_pixels(rgb, tiles, palettes, dither_method):
    height, width = rgb.shape[:2]
    # Cluster numbers from another frame have no relation to palette IDs.
    # Score every palette using the original pixels and its actual opaque colors.
    indices, labels = map_tiles(tiles, palettes)
    grid = labels.reshape(height // 8, width // 8)
    if dither_method == DITHER_FLOYD_STEINBERG:
        return _floyd_steinberg(rgb, grid, palettes), grid
    if dither_method == DITHER_ORDERED:
        # Center the pattern on the original RGB, before 5-bit rounding.
        pattern = np.tile(_BAYER_4x4_SCALED, (2, 2)).reshape(64, 1)
        shifted = (tiles + pattern * (31.0 / 255.0)).clip(0, 31)
        for p, colors in enumerate(palette_colors(palettes)):
            mask = labels == p
            distances = color_distances(shifted[mask].reshape(-1, 3), colors)
            indices[mask] = distances.argmin(axis=1).reshape(-1, 64) + 1
    elif dither_method != DITHER_NONE:
        raise ValueError(f'Unknown dither method {dither_method}')
    blocks = indices.reshape(height // 8, width // 8, 8, 8)
    return blocks.transpose(0, 2, 1, 3).reshape(height, width), grid


def _orientations(blocks):
    """Yield 8x8 blocks in SNES order (bit 14 horizontal, bit 15 vertical)."""
    yield blocks
    yield blocks[:, :, ::-1]
    yield blocks[:, ::-1]
    yield blocks[:, ::-1, ::-1]


def encode_tiles_4bpp(pixel_indices, tile_palettes, width, height):
    """Encode 4bpp tiles, sharing exact and mirrored patterns across palettes."""
    tiles = pixel_indices.reshape(height // 8, 8, width // 8, 8)
    tiles = tiles.transpose(0, 2, 1, 3).reshape(-1, 8, 8)
    tilemap = np.asarray(tile_palettes, dtype='<u2').ravel() << 10
    lookup = {}
    unique = []
    for i, tile in enumerate(tiles):
        key = tile.tobytes()
        if key not in lookup:
            index = len(unique)
            unique.append(tile)
            for flip, variant in enumerate(_orientations(tile[None])):
                lookup.setdefault(variant.tobytes(), index | (flip << 14))
        tilemap[i] |= lookup[key]

    # Two pairs of planes, interleaved per scanline, most significant bit first.
    planes = np.asarray(unique)[:, :, None, :] >> np.arange(4, dtype=np.uint8)[None, :, None]
    packed = np.packbits(planes & 1, axis=-1).reshape(-1, 8, 2, 2)
    return packed.transpose(0, 2, 1, 3).tobytes(), tilemap.astype('<u2').tobytes()


def per_tile_palette_optimize(png_path, pal_file, tile_file, map_file,
                              num_palettes=PALETTES, dither_method=DEFAULT_DITHER,
                              grayscale=False, shared_palette=None,
                              palette_method='tileaware'):
    """Encode full-color PNG pixels, returning the RGB source for tile reduction."""
    if not 1 <= num_palettes <= PALETTES:
        raise ValueError(f'Expected 1..{PALETTES} palettes')
    rgb = _load_rgb(png_path, grayscale)
    tiles = _rgb_tiles(rgb)
    palettes = shared_palette
    if palettes is None:
        palettes = _fit_palettes(tiles, num_palettes, palette_method)
    elif np.shape(palettes) != (num_palettes, 16):
        raise ValueError('Shared palette must contain 16 colors per sub-palette')

    indices, labels = _map_pixels(rgb, tiles, palettes, dither_method)
    tile_data, tilemap_data = encode_tiles_4bpp(indices, labels, rgb.shape[1], rgb.shape[0])
    Path(pal_file).write_bytes(np.asarray(palettes, dtype='<u2').tobytes())
    Path(tile_file).write_bytes(tile_data)
    Path(map_file).write_bytes(tilemap_data)
    return rgb


def decode_tiles_4bpp_rgb(tiles_raw, palette_rgb, tile_pal_offsets=None):
    """Decode SNES 4BPP tiles to RGB values using the frame's actual palette.

    tiles_raw: (N, 32) uint8 array of raw SNES 4BPP tile data
    palette_rgb: (C, 3) float32 array of RGB values (C=16 single, C=128 multi)
    tile_pal_offsets: optional (N,) uint16, per-tile palette base offset
                      (palette_num * 16). If None, all tiles use palette 0.
    Returns: (N, 192) float32 array (64 pixels x 3 RGB channels)

    SNES 4BPP tile format (32 bytes per 8x8 tile):
      Bytes  0-15: bitplanes 0,1 interleaved by row (2 bytes/row x 8 rows)
      Bytes 16-31: bitplanes 2,3 interleaved by row (2 bytes/row x 8 rows)
    Each pixel's 4-bit color index = bp0 | (bp1<<1) | (bp2<<2) | (bp3<<3)
    """
    indices = _decode_indices(tiles_raw).reshape(len(tiles_raw), 64)
    if tile_pal_offsets is not None:
        indices = indices.astype(np.uint16) + tile_pal_offsets[:, None]
    return palette_rgb[indices].reshape(len(tiles_raw), 192)


def _decode_indices(tiles):
    planes = np.unpackbits(tiles.reshape(-1, 2, 8, 2, 1), axis=-1)
    planes = planes.transpose(0, 2, 4, 1, 3).reshape(-1, 8, 8, 4)
    return planes @ np.array([1, 2, 4, 8], dtype=np.uint8)


def _replacement_costs(indices, entries, palette, source):
    """Score every stored pattern in each position's own palette, including flips."""
    costs = np.full((len(entries), len(indices)), np.inf, dtype=np.float32)
    flips = np.zeros(costs.shape, dtype=np.uint16)
    pal_ids = (entries >> 10) & 7
    weights = np.sqrt(RGB_WEIGHTS)
    for p in np.unique(pal_ids):
        rows = np.flatnonzero(pal_ids == p)
        target = (source[rows] * weights).reshape(len(rows), -1)
        candidates = palette[16 * int(p) + indices] * weights
        # A flip changes the dot product but leaves the squared norm unchanged.
        norms = (target * target).sum(axis=1)[:, None] + (candidates ** 2).sum(axis=(1, 2, 3))
        for flip, oriented in enumerate(_orientations(candidates)):
            distance = norms - 2 * (target @ oriented.reshape(len(indices), -1).T)
            better = distance < costs[rows]
            costs[rows] = np.where(better, distance, costs[rows])
            flips[rows] = np.where(better, flip << 14, flips[rows])
    return costs, flips


def _select_patterns(costs, current, max_tiles):
    """Remove the pattern whose loss costs least across all map references.

    Track the next surviving choice at each position. If a replacement itself
    gets removed later, rescore against the original pixels, never a merge chain.
    """
    rows = np.arange(len(current))
    alive = np.ones(costs.shape[1], dtype=bool)
    error = costs[rows, current]
    costs[rows, current] = np.inf
    alternate = costs.argmin(axis=1)
    for _ in range(len(alive) - max_tiles):
        increase = costs[rows, alternate] - error
        penalty = np.bincount(current, weights=increase, minlength=len(alive))
        penalty[~alive] = np.inf
        drop = penalty.argmin()
        alive[drop] = False
        moved = current == drop
        current[moved] = alternate[moved]
        error[moved] = costs[moved, current[moved]]
        costs[:, drop] = np.inf
        costs[moved, current[moved]] = np.inf
        changed = moved | (alternate == drop)
        alternate[changed] = costs[changed].argmin(axis=1)
    return alive


def reduce_tiles(tile_file, tilemap_file, palette_file, max_tiles=MAX_TILES,
                 source_rgb=None):
    """Fit the VRAM budget with source-aware, palette-safe pattern reuse."""
    if not 1 <= max_tiles <= MAX_TILES:
        raise ValueError(f'Expected 1..{MAX_TILES} tiles')
    tiles = np.frombuffer(Path(tile_file).read_bytes(), dtype=np.uint8).reshape(-1, 32)
    if len(tiles) <= max_tiles:
        return

    palette = read_snes_palette(palette_file)
    entries = np.frombuffer(Path(tilemap_file).read_bytes(), dtype='<u2')
    original = entries & 0x3ff
    indices = _decode_indices(tiles)
    if source_rgb is None:
        # Standalone reduction of an existing frame, including mirrored entries.
        displayed = np.stack(list(_orientations(indices)))[entries >> 14, original]
        source = palette[displayed + ((entries >> 10) & 7)[:, None, None] * 16]
    else:
        h, w = source_rgb.shape[:2]
        source = source_rgb.reshape(h // 8, 8, w // 8, 8, 3).transpose(0, 2, 1, 3, 4)
        source = source.reshape(-1, 8, 8, 3)

    costs, flips = _replacement_costs(indices, entries, palette, source)
    current = original.copy()
    alive = _select_patterns(costs, current, max_tiles)
    flags = entries & 0xfc00
    moved = current != original
    flags[moved] = (flags[moved] & 0x3c00) | flips[moved, current[moved]]
    remap = (np.cumsum(alive) - 1).astype(np.uint16)
    Path(tile_file).write_bytes(tiles[alive].tobytes())
    Path(tilemap_file).write_bytes((flags | remap[current]).astype('<u2').tobytes())


def convert_frame_superfamiconv(png_path, num_palettes=PALETTES,
                                dither_method=DEFAULT_DITHER,
                                max_tiles=MAX_TILES, grayscale=False,
                                shared_palette=None,
                                palette_method='tileaware'):
    """Convert one PNG frame to SNES tiles/tilemap/palette.

    Uses per-tile sub-palette optimization with configurable dithering
    for smooth gradients and high color fidelity.
    """
    base = os.path.splitext(png_path)[0]
    pal_file = base + '.palette'
    tile_file = base + '.tiles'
    map_file = base + '.tilemap'

    try:
        if not 1 <= max_tiles <= MAX_TILES:
            raise ValueError(f'Expected 1..{MAX_TILES} tiles')
        source = per_tile_palette_optimize(
            png_path, pal_file, tile_file, map_file, num_palettes=num_palettes,
            dither_method=dither_method, grayscale=grayscale,
            shared_palette=shared_palette, palette_method=palette_method)
        reduce_tiles(tile_file, map_file, pal_file, max_tiles, source_rgb=source)
        pad_tilemap(map_file)
    except Exception as e:
        return False, str(e)

    return True, ""


def compute_chapter_palette(pngs, num_palettes, grayscale, palette_method):
    """Sample the whole chapter, including its last frame, for both CLI and GUI."""
    sample = np.linspace(0, len(pngs) - 1, min(20, len(pngs)), dtype=int)
    return compute_shared_palette([pngs[i] for i in sample], num_palettes,
                                  grayscale, palette_method)


def convert_chapter_frames(chapter_dir, max_workers=4, num_palettes=PALETTES,
                           dither_method=DEFAULT_DITHER, max_tiles=MAX_TILES,
                           grayscale=False, shared_palette_enabled=False,
                           palette_method='tileaware'):
    """Convert all PNG frames in a chapter directory to SNES tiles."""
    pngs = sorted(glob.glob(os.path.join(chapter_dir, "*.gfx_video.png")))
    if not pngs:
        return 0

    shared_pal = None
    if shared_palette_enabled:
        shared_pal = compute_chapter_palette(pngs, num_palettes, grayscale, palette_method)

    converted = 0
    failed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(convert_frame_superfamiconv, p,
                                   num_palettes=num_palettes,
                                   dither_method=dither_method,
                                   max_tiles=max_tiles,
                                   grayscale=grayscale,
                                   shared_palette=shared_pal,
                                   palette_method=palette_method): p for p in pngs}
        for future in concurrent.futures.as_completed(futures):
            success, err = future.result()
            if success:
                converted += 1
            else:
                failed += 1
                if failed <= 3:  # Only print first few errors
                    print(f"    WARN: Failed {os.path.basename(futures[future])}: {err}")

    return converted


def _conversion_signature(pngs, args):
    """Invalidate legacy conversions and any change to input frames or quality."""
    return {
        'encoder': 2,
        'method': args.palette_method, 'palettes': args.palettes,
        'shared': args.shared_palette, 'dither': args.dither,
        'grayscale': args.grayscale, 'tiles': args.max_tiles,
        'frames': [[p.name, p.stat().st_mtime_ns, p.stat().st_size] for p in pngs],
    }


def _cache_matches(stamp, signature, pngs):
    try:
        if json.loads(stamp.read_text()) != signature:
            return False
        for p in pngs:
            size = p.with_suffix('.tiles').stat().st_size
            if (not 0 < size <= 32 * signature['tiles'] or size % 32
                    or p.with_suffix('.tilemap').stat().st_size != TILEMAP_TARGET_SIZE
                    or p.with_suffix('.palette').stat().st_size != 32 * signature['palettes']):
                return False
        return True
    except (OSError, ValueError):
        return False


# ---------- Main Pipeline ----------
def main():
    parser = argparse.ArgumentParser(description='Generate MSU-1 .msu video data')
    parser.add_argument('--workers', type=int, default=8,
                        help='Parallel workers for tile conversion (default: 8)')
    parser.add_argument('--chapter', type=str,
                        help='Process a single chapter by name')
    parser.add_argument('--skip-extract', action='store_true',
                        help='Skip frame extraction (use existing PNGs)')
    parser.add_argument('--skip-convert', action='store_true',
                        help='Skip tile conversion (use existing tiles)')
    parser.add_argument('--skip-package', action='store_true',
                        help='Skip .msu packaging step')
    parser.add_argument('--skip-audio', action='store_true',
                        help='Skip audio extraction')
    parser.add_argument('--clean', action='store_true',
                        help='Remove existing video frames before extraction')
    parser.add_argument('--framefile', type=str, default=DEFAULT_FRAMEFILE,
                        help='Path to Daphne framefile (default: %(default)s)')
    parser.add_argument('--content-root', type=str, default=DEFAULT_CONTENT_ROOT,
                        help='Path to Daphne content directory (default: %(default)s)')
    parser.add_argument('--dither', type=str, default=DEFAULT_DITHER,
                        choices=[DITHER_NONE, DITHER_FLOYD_STEINBERG, DITHER_ORDERED],
                        help='Dithering method (default: %(default)s)')
    parser.add_argument('--palettes', type=int, default=PALETTES,
                        help='Number of sub-palettes per frame (default: %(default)s)')
    parser.add_argument('--max-tiles', type=int, default=MAX_TILES,
                        help='Maximum tiles per frame (default: %(default)s)')
    parser.add_argument('--grayscale', action='store_true',
                        help='Convert frames to grayscale before processing')
    parser.add_argument('--shared-palette', action='store_true',
                        help='Use shared palette across all frames in each chapter')
    parser.add_argument('--palette-method', type=str, default='tileaware',
                        choices=['kmeans', 'tileaware'],
                        help='Palette optimization method (default: %(default)s)')
    parser.add_argument('--scale-mode', type=str, default=SCALE_STRETCH,
                        choices=[SCALE_STRETCH, SCALE_FIT, SCALE_CROP],
                        help='Frame scaling mode (default: %(default)s)')
    parser.add_argument('--aspect-ratio', type=str, default=None,
                        help='Aspect ratio override for fit/crop modes (e.g. 16:9)')
    parser.add_argument('--scene', type=str, default=None,
                        choices=list(SCENE_PREFIXES.keys()),
                        help='Process only chapters belonging to a specific scene')
    args = parser.parse_args()
    if args.workers < 1:
        parser.error('--workers must be positive')
    if not 1 <= args.palettes <= PALETTES:
        parser.error(f'--palettes must be in 1..{PALETTES}')
    if not 1 <= args.max_tiles <= MAX_TILES:
        parser.error(f'--max-tiles must be in 1..{MAX_TILES}')

    # Resolve scene filter to chapter prefix
    scene_prefix = None
    if args.scene:
        scene_prefix = SCENE_PREFIXES.get(args.scene)
        if not scene_prefix:
            print(f"ERROR: Unknown scene '{args.scene}'")
            sys.exit(1)

    print("=" * 60)
    print("MSU-1 Video Data Generator")
    print("=" * 60)
    print(f"Chapters dir: {CHAPTERS_DIR}")
    print(f"Output MSU:   {OUTPUT_MSU}")
    print(f"Workers:      {args.workers}")

    print(f"ffmpeg:       {FFMPEG}")
    print(f"Dithering:    {args.dither}")
    print(f"Palette opt:  {args.palette_method}")
    print(f"Palettes:     {args.palettes}")
    print(f"Max tiles:    {args.max_tiles}")
    print(f"Scale mode:   {args.scale_mode}")
    if args.aspect_ratio:
        print(f"Aspect ratio: {args.aspect_ratio}")
    if args.grayscale:
        print(f"Grayscale:    Yes")
    if args.shared_palette:
        print(f"Shared pal:   Yes (per-chapter)")
    if args.scene:
        print(f"Scene filter: {args.scene} (prefix: {scene_prefix})")

    if not (args.skip_extract and args.skip_audio):
        if not os.path.exists(args.framefile):
            parser.error(f"Daphne framefile not found: {args.framefile}")
        daphne_segments = parse_framefile(args.framefile, args.content_root)
        if not daphne_segments:
            parser.error("Framefile parsed 0 segments")
        content_dir = os.path.dirname(daphne_segments[0]['m2v_path'])
        if not os.path.isdir(content_dir):
            parser.error(f"Content root not found: {content_dir}")
        print(f"Framefile:    {args.framefile} ({len(daphne_segments)} segments)")
        print(f"Content root: {content_dir}")

    # Build chapter list
    chapters = []
    for chapter_name in sorted(os.listdir(CHAPTERS_DIR)):
        chapter_dir = os.path.join(CHAPTERS_DIR, chapter_name)
        if not os.path.isdir(chapter_dir):
            continue
        xml_path = os.path.join(EVENTS_DIR, chapter_name + '.xml')
        if not os.path.exists(xml_path):
            print(f"WARN: No XML for chapter {chapter_name}, skipping")
            continue
        if args.chapter and chapter_name != args.chapter:
            continue
        if scene_prefix and not chapter_name.startswith(scene_prefix):
            continue
        chapters.append((chapter_name, chapter_dir, xml_path))

    print(f"Found {len(chapters)} chapters to process\n")

    # Phase 1: Extract video frames from .m2v segments
    total_frames = 0
    extract_errors = 0
    skipped_no_frame = 0
    if not args.skip_extract:
        print("--- Phase 1: Extracting video frames (ffmpeg from .m2v) ---")
        extract_start = time.time()

        for i, (name, cdir, xml) in enumerate(chapters):
            info = parse_chapter_xml(xml)
            if info['duration_ms'] <= 0:
                print(f"[{i+1:3d}/{len(chapters)}] {name}: skip (0 duration)")
                continue

            if args.clean:
                for f in glob.glob(os.path.join(cdir, "*.gfx_video.png")):
                    os.remove(f)

            existing = glob.glob(os.path.join(cdir, "*.gfx_video.png"))
            if existing and not args.clean:
                n = len(existing)
                print(f"[{i+1:3d}/{len(chapters)}] {name}: {n} frames (cached)")
                total_frames += n
                continue

            if info.get('start_frame') is None:
                print(f"[{i+1:3d}/{len(chapters)}] {name}: SKIP (no start_frame)")
                skipped_no_frame += 1
                continue

            n = extract_chapter_frames_from_segment(info, cdir, daphne_segments,
                                                     scale_mode=args.scale_mode,
                                                     aspect_ratio=args.aspect_ratio)
            if n > 0:
                total_frames += n
                print(f"[{i+1:3d}/{len(chapters)}] {name}: {n} frames (from .m2v)")
            elif n == 0:
                print(f"[{i+1:3d}/{len(chapters)}] {name}: 0 frames (no segment)")
            else:
                print(f"[{i+1:3d}/{len(chapters)}] {name}: EXTRACTION ERROR")
                extract_errors += 1

        extract_elapsed = time.time() - extract_start
        print(f"\nExtraction done: {total_frames} frames in {extract_elapsed:.1f}s "
              f"({extract_errors} errors, {skipped_no_frame} skipped no start_frame)\n")
    else:
        for name, cdir, xml in chapters:
            total_frames += len(glob.glob(os.path.join(cdir, "*.gfx_video.png")))
        print(f"Skipping extraction. {total_frames} existing PNG frames found.\n")

    if args.skip_extract and not args.skip_convert and not total_frames:
        parser.error('No extracted PNGs in the selected chapters. Run with extraction enabled.')

    # Phase 1b: Extract audio per chapter from .ogg segments
    total_audio = 0
    audio_errors = 0
    if not args.skip_audio:
        print("--- Phase 1b: Extracting audio per chapter (ffmpeg from .ogg) ---")
        audio_start = time.time()

        for i, (name, cdir, xml) in enumerate(chapters):
            info = parse_chapter_xml(xml)
            if info['duration_ms'] <= 0:
                continue

            pcm_path = os.path.join(cdir, "sfx_video.pcm")
            if os.path.exists(pcm_path) and not args.clean:
                total_audio += 1
                if (i + 1) % 50 == 0 or i == len(chapters) - 1:
                    print(f"[{i+1:3d}/{len(chapters)}] {name}: audio (cached)")
                continue

            if extract_chapter_audio_from_segment(info, cdir, daphne_segments):
                total_audio += 1
                if (i + 1) % 50 == 0 or i == len(chapters) - 1:
                    print(f"[{i+1:3d}/{len(chapters)}] {name}: audio (from .ogg)")
            else:
                audio_errors += 1
                if audio_errors <= 5:
                    print(f"[{i+1:3d}/{len(chapters)}] {name}: AUDIO ERROR")

        audio_elapsed = time.time() - audio_start
        print(f"\nAudio extraction done: {total_audio} chapters in {audio_elapsed:.1f}s "
              f"({audio_errors} errors)\n")
    else:
        for name, cdir, xml in chapters:
            if os.path.exists(os.path.join(cdir, "sfx_video.pcm")):
                total_audio += 1
        print(f"Skipping audio extraction. {total_audio} existing PCM files found.\n")

    # Phase 1c: Copy PCM files to numbered output files (SuperDragonsLairArcade-{chapterID}.pcm)
    pcm_copied = 0
    if total_audio > 0:
        print("--- Phase 1c: Copying PCM files to numbered output ---")
        build_dir = os.path.dirname(OUTPUT_MSU)
        os.makedirs(build_dir, exist_ok=True)
        final_dir = str(DISTRIBUTION)
        os.makedirs(final_dir, exist_ok=True)
        base_name = os.path.splitext(os.path.basename(OUTPUT_MSU))[0]

        for name, cdir, xml in chapters:
            pcm_path = os.path.join(cdir, "sfx_video.pcm")
            if not os.path.exists(pcm_path):
                continue

            # Read chapter ID from chapter.id.NNN file
            id_files = [f for f in os.listdir(cdir) if f.startswith('chapter.id')]
            if not id_files:
                continue
            try:
                chapter_id = int(id_files[0].split('chapter.id')[-1].lstrip('.'))
            except ValueError:
                continue

            out_name = f"{base_name}-{chapter_id}.pcm"
            build_pcm = os.path.join(build_dir, out_name)
            shutil.copy2(pcm_path, build_pcm)
            pcm_copied += 1

            if os.path.isdir(final_dir):
                shutil.copy2(pcm_path, os.path.join(final_dir, out_name))

        print(f"Copied {pcm_copied} PCM files to {build_dir}")
        if os.path.isdir(final_dir):
            print(f"Also copied to {final_dir}")
        print()

    # Phase 1d: Copy dragon roar PCM (track 900) to build and distribution directories
    if os.path.exists(DRAGON_ROAR_PCM):
        build_dir = os.path.dirname(OUTPUT_MSU)
        final_dir = str(DISTRIBUTION)
        os.makedirs(final_dir, exist_ok=True)
        os.makedirs(build_dir, exist_ok=True)
        roar_name = os.path.basename(DRAGON_ROAR_PCM)
        shutil.copy2(DRAGON_ROAR_PCM, os.path.join(build_dir, roar_name))
        shutil.copy2(DRAGON_ROAR_PCM, os.path.join(final_dir, roar_name))
        print(f"Copied dragon roar PCM (track 900) to build + distribution directories\n")
    else:
        print(f"WARNING: Dragon roar PCM not found at {DRAGON_ROAR_PCM}\n"
              f"  Run: python3 tools/convert_roar_pcm.py\n")


    # Phase 2: Convert frames to SNES tiles
    total_converted = 0
    if not args.skip_convert:
        print(f"--- Phase 2: Converting frames to SNES tiles ({args.dither} dither, {args.workers} workers) ---")
        convert_start = time.time()

        for i, (name, cdir, xml) in enumerate(chapters):
            pngs = sorted(Path(cdir).glob("*.gfx_video.png"))
            if not pngs:
                continue

            stamp = Path(cdir) / ".msu-encoder.json"
            signature = _conversion_signature(pngs, args)
            if not args.clean and _cache_matches(stamp, signature, pngs):
                print(f"[{i+1:3d}/{len(chapters)}] {name}: {len(pngs)} tiles (cached)")
                total_converted += len(pngs)
                continue

            # An interrupted rebuild must not leave an old, valid-looking stamp.
            stamp.unlink(missing_ok=True)

            n = convert_chapter_frames(cdir, max_workers=args.workers,
                                       num_palettes=args.palettes,
                                       dither_method=args.dither,
                                       max_tiles=args.max_tiles,
                                       grayscale=args.grayscale,
                                       shared_palette_enabled=args.shared_palette,
                                       palette_method=args.palette_method)
            if n != len(pngs):
                sys.exit(f"ERROR: {name} converted {n}/{len(pngs)} frames. Packaging stopped.")
            stamp.write_text(json.dumps(signature))
            total_converted += n
            print(f"[{i+1:3d}/{len(chapters)}] {name}: {n}/{len(pngs)} converted")

        convert_elapsed = time.time() - convert_start
        print(f"\nConversion done: {total_converted} tiles in {convert_elapsed:.1f}s\n")
    else:
        for name, cdir, xml in chapters:
            total_converted += len(glob.glob(os.path.join(cdir, "*.gfx_video.tiles")))
        print(f"Skipping conversion. {total_converted} existing tile files found.\n")

    # Phase 3: Package .msu file
    if not args.skip_package:
        print("--- Phase 3: Packaging .msu file ---")

        # Ensure build directory exists
        os.makedirs(os.path.dirname(OUTPUT_MSU), exist_ok=True)

        cmd = [
            sys.executable, MSU_WRITER,
            '-title', "SUPER DRAGON'S LAIR",
            '-infilebase', CHAPTERS_DIR,
            '-outfile', OUTPUT_MSU,
            '-bpp', str(BPP),
            '-fps', str(FPS),
        ]
        print(f"Running: {' '.join(cmd)}")
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
        if result.returncode == 0:
            msu_size = os.path.getsize(OUTPUT_MSU) if os.path.exists(OUTPUT_MSU) else 0
            print(f"Success! MSU file: {OUTPUT_MSU} ({msu_size / 1024 / 1024:.1f} MB)")
            if result.stdout.strip():
                print(result.stdout.strip())

            # Copy to distribution folder
            final_path = os.path.normpath(FINAL_MSU_PATH)
            os.makedirs(os.path.dirname(final_path), exist_ok=True)
            shutil.copy2(OUTPUT_MSU, final_path)
            print(f"Copied to: {final_path}")
        else:
            print(f"ERROR packaging .msu:")
            print(result.stderr)
            sys.exit(1)
    else:
        print("Skipping .msu packaging.\n")

    print("\n" + "=" * 60)
    print("Done!")
    print(f"  Frames extracted: {total_frames}")
    print(f"  Audio extracted:  {total_audio}")
    print(f"  Tiles converted:  {total_converted}")
    if os.path.exists(OUTPUT_MSU):
        print(f"  MSU file size:    {os.path.getsize(OUTPUT_MSU) / 1024 / 1024:.1f} MB")
    print("=" * 60)


if __name__ == '__main__':
    main()

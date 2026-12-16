#!/usr/bin/env python3
"""
Tile-aware palette optimizer for SNES graphics.

Jointly assigns tiles to sub-palettes and optimizes palette colors using
iterative k-means, minimizing per-tile quantization error with perceptual
color weighting. Based on tiledpalettequant by Rilden
(https://github.com/rilden/tiledpalettequant).

Can be used as a standalone CLI tool or imported as a library by other
tools (e.g. snes_room_converter.py).

Usage:
    # Basic usage
    python tools/tiledpalettequant.py input.png -o output.pal

    # Custom palette configuration
    python tools/tiledpalettequant.py input.png -o output.pal \\
        --palettes 8 --colors 16 --transparent 000000

    # JSON output with tile assignments
    python tools/tiledpalettequant.py input.png --json output.json

    # Verification PNG
    python tools/tiledpalettequant.py input.png -o output.pal --verify
"""

import argparse
import json
import logging
import struct
import sys
from pathlib import Path

import numpy as np

log = logging.getLogger('tiledpalettequant')

# Default SNES Mode 1 BG1 parameters
DEFAULT_NUM_PALETTES = 8
DEFAULT_COLORS_PER_PALETTE = 16
DEFAULT_TILE_SIZE = 8


# ---------------------------------------------------------------------------
# Color-space helpers
# ---------------------------------------------------------------------------

def rgb_to_bgr555(r, g, b):
    """Convert 8-bit RGB to SNES BGR555 (15-bit word)."""
    return int(((r >> 3) & 0x1F) |
               (((g >> 3) & 0x1F) << 5) |
               (((b >> 3) & 0x1F) << 10))


def bgr555_to_rgb(word):
    """Convert SNES BGR555 to 8-bit RGB tuple."""
    return (
        (word & 0x1F) << 3,
        ((word >> 5) & 0x1F) << 3,
        ((word >> 10) & 0x1F) << 3,
    )


def _bgr555_to_components(colors):
    """Decompose BGR555 array into float R, G, B component arrays (0-31)."""
    arr = np.asarray(colors, dtype=np.int32)
    return (arr & 0x1F).astype(np.float64), \
           ((arr >> 5) & 0x1F).astype(np.float64), \
           ((arr >> 10) & 0x1F).astype(np.float64)


def _components_to_bgr555(r, g, b):
    """Convert float R, G, B (0-31) back to BGR555 uint16."""
    ri = np.clip(np.round(r), 0, 31).astype(np.int32)
    gi = np.clip(np.round(g), 0, 31).astype(np.int32)
    bi = np.clip(np.round(b), 0, 31).astype(np.int32)
    return (ri | (gi << 5) | (bi << 10)).astype(np.uint16)


# All fitting, tile assignment and pixel mapping use the same RGB metric.
# Give luminance detail more weight without discarding blue/purple shading.
RGB_WEIGHTS = np.array([2.0, 3.0, 1.5], dtype=np.float32)


def color_distances(pixels, centers):
    """Weighted squared distances, without an N x K x 3 temporary."""
    weighted = centers * RGB_WEIGHTS
    distances = pixels @ (-2 * weighted).T
    distances += (centers * weighted).sum(axis=1)
    distances += (pixels * pixels * RGB_WEIGHTS).sum(axis=1)[:, None]
    return np.maximum(distances, 0, out=distances)


def _fit_colors(colors, counts, size):
    """Weighted Lloyd fitting with deterministic seeds and a discrete final pass."""
    if len(colors) <= size:
        return colors[np.arange(size) % len(colors)].round()

    centers = np.empty((size, 3), dtype=np.float32)
    centers[0] = np.average(colors, weights=counts, axis=0)
    # Seed poorly represented shades, balancing area against rare highlights.
    importance = counts ** 0.65
    nearest = np.full(len(colors), np.inf)
    for i in range(1, size):
        distance = color_distances(colors, centers[i-1:i])[:, 0]
        nearest = np.minimum(nearest, distance)
        centers[i] = colors[np.argmax(importance * nearest)]

    for iteration in range(10):
        distances = color_distances(colors, centers)
        labels = distances.argmin(axis=1)
        mass = np.bincount(labels, weights=counts, minlength=size)
        sums = np.stack([np.bincount(labels, weights=counts * channel, minlength=size)
                         for channel in colors.T], axis=1)
        updated = (sums / np.maximum(mass, 1)[:, None]).astype(np.float32)
        # After initialization, optimize on the actual 5-bit hardware grid.
        if iteration >= 5:
            updated = updated.round()
        if not mass.all():
            error = distances.min(axis=1)
            for i in np.flatnonzero(mass == 0):
                updated[i] = colors[np.argmax(error * counts)].round()
                error = np.minimum(error, color_distances(colors, updated[i:i+1])[:, 0])
        if np.array_equal(centers, updated):
            break
        centers = updated
    return centers.round()


def _color_bins(tiles):
    """Group pixels by 15-bit word, keeping each bin's true RGB mean and area."""
    pixels = tiles.reshape(-1, 3)
    words = _components_to_bgr555(*pixels.T)
    counts = np.bincount(words)
    used = counts > 0
    keys = (np.cumsum(used) - 1)[words].reshape(tiles.shape[:2])
    sums = np.stack([np.bincount(words, weights=channel) for channel in pixels.T], axis=1)
    colors = (sums[used] / counts[used, None]).astype(np.float32)
    return colors, keys


def fit_tile_palettes(tiles, num_palettes=8, colors_per_palette=16, trans_color=0,
                      initial_labels=None):
    """Fit opaque colors to (tiles, pixels, RGB) floats in 0..31 units.

    Split the group with the largest total error, then reconsider the whole
    frame against the rounded palettes. K-means callers supply a fixed initial
    partition instead. Index zero stays reserved, even for opaque black pixels.
    """
    colors, keys = _color_bins(tiles)
    n = len(tiles)
    size = colors_per_palette - 1
    palettes = np.zeros((num_palettes, size, 3), dtype=np.float32)
    errors = np.full((num_palettes, n), np.inf, dtype=np.float32)
    previous = [None] * num_palettes
    if initial_labels is None:
        labels = np.zeros(n, dtype=int)
        # Contrasting line art and flat fills can have identical mean colors.
        features = np.hstack([tiles.mean(axis=1), tiles.std(axis=1)])
        features *= np.tile(np.sqrt(RGB_WEIGHTS), 2)
        group_counts = range(1, num_palettes + 1)
    else:
        labels = initial_labels
        group_counts = [num_palettes]

    for groups in group_counts:
        if groups > 1 and initial_labels is None:
            costs = np.bincount(labels, weights=errors[:groups-1].min(axis=0),
                                minlength=groups-1)
            # Ignore singleton and constant groups that cannot be split.
            for worst in np.argsort(-costs):
                selected = labels == worst
                points = features[selected]
                if len(points) < 2:
                    continue
                axis = points.var(axis=0).argmax()
                threshold = points[:, axis].mean()
                split = selected & (features[:, axis] > threshold)
                if split.any() and split.sum() < len(points):
                    labels[split] = groups - 1
                    previous[worst] = None
                    break
            else:
                break

        for _ in range(10 if groups == num_palettes else 3):
            for p in range(groups):
                counts = np.bincount(keys[labels == p].ravel(), minlength=len(colors))
                if not counts.any() or np.array_equal(counts, previous[p]):
                    continue
                used = counts > 0
                candidate = _fit_colors(colors[used], counts[used], size)
                cost = color_distances(colors, candidate).min(axis=1)[keys].sum(axis=1)
                # Re-seeding must never make the current assignment worse.
                mask = labels == p
                if previous[p] is None or cost[mask].sum() < errors[p, mask].sum():
                    palettes[p] = candidate
                    errors[p] = cost
                previous[p] = counts

            updated = errors[:groups].argmin(axis=0)
            if initial_labels is not None or np.array_equal(labels, updated):
                break
            labels = updated

    words = _components_to_bgr555(*palettes.transpose(2, 0, 1))
    return [[trans_color] + row.tolist() for row in words]


def palette_colors(palettes):
    """Unpack only opaque colors into floating-point 0..31 RGB."""
    words = np.asarray(palettes, dtype=np.uint16)[:, 1:]
    return np.stack(_bgr555_to_components(words), axis=-1).astype(np.float32)


def map_tiles(tiles, palettes):
    """Choose a real palette for every tile and retain its nearest pixel indices."""
    flat = tiles.reshape(-1, 3)
    best = np.full(len(tiles), np.inf)
    labels = np.zeros(len(tiles), dtype=np.uint8)
    indices = np.zeros(tiles.shape[:2], dtype=np.uint8)
    for p, centers in enumerate(palette_colors(palettes)):
        distances = color_distances(flat, centers)
        nearest = distances.argmin(axis=1)
        error = distances[np.arange(len(flat)), nearest].reshape(tiles.shape[:2]).sum(axis=1)
        better = error < best
        best[better] = error[better]
        labels[better] = p
        indices[better] = nearest.reshape(tiles.shape[:2])[better] + 1
    return indices, labels


def build_palettes_tileaware(snes_tiles, num_palettes=DEFAULT_NUM_PALETTES,
                             colors_per_palette=DEFAULT_COLORS_PER_PALETTE,
                             trans_color=None):
    """BGR555 entry point returning palettes, indexed tiles and sub-palette IDs."""
    tiles = np.stack(_bgr555_to_components(snes_tiles), axis=-1).astype(np.float32)
    tiles = tiles.reshape(len(snes_tiles), -1, 3)
    palettes = fit_tile_palettes(tiles, num_palettes, colors_per_palette, trans_color or 0)
    indices, labels = map_tiles(tiles, palettes)
    return palettes, indices.reshape(snes_tiles.shape), labels


# ---------------------------------------------------------------------------
# CLI support
# ---------------------------------------------------------------------------

def _load_png_as_tiles(png_path, tile_size=DEFAULT_TILE_SIZE):
    """Load a PNG image and split into BGR555 tiles.

    Returns (snes_tiles, width_px, height_px, width_tiles, height_tiles).
    snes_tiles: (n_tiles, tile_size, tile_size) uint16 BGR555
    """
    from PIL import Image

    img = Image.open(png_path).convert('RGB')
    width_px, height_px = img.size

    if width_px % tile_size or height_px % tile_size:
        raise ValueError(
            f"Image {width_px}x{height_px} not evenly divisible by tile size {tile_size}")

    width_tiles = width_px // tile_size
    height_tiles = height_px // tile_size

    rgb = np.array(img, dtype=np.int32)
    snes_pixels = (
        ((rgb[:, :, 0] >> 3) & 0x1F) |
        (((rgb[:, :, 1] >> 3) & 0x1F) << 5) |
        (((rgb[:, :, 2] >> 3) & 0x1F) << 10)
    ).astype(np.uint16)

    snes_tiles = snes_pixels.reshape(
        height_tiles, tile_size, width_tiles, tile_size
    ).transpose(0, 2, 1, 3).reshape(-1, tile_size, tile_size)

    return snes_tiles, width_px, height_px, width_tiles, height_tiles


def _write_pal_file(palettes, output_path):
    """Write palettes as SNES CGRAM binary (BGR555, little-endian)."""
    data = bytearray()
    for pal in palettes:
        for color in pal:
            data += struct.pack('<H', color & 0x7FFF)
    Path(output_path).write_bytes(bytes(data))
    return len(data)


def _write_json_output(palettes, tile_pal_ids, output_path, width_tiles, height_tiles):
    """Write JSON with palettes and tile assignments."""
    pal_rgb = []
    for pal in palettes:
        pal_rgb.append([
            {'bgr555': int(c), 'rgb': list(bgr555_to_rgb(c))} for c in pal
        ])

    assignments = []
    for i, pid in enumerate(tile_pal_ids):
        row = i // width_tiles
        col = i % width_tiles
        assignments.append({'tile': i, 'row': row, 'col': col, 'palette': int(pid)})

    result = {
        'num_palettes': len(palettes),
        'colors_per_palette': len(palettes[0]) if palettes else 0,
        'width_tiles': width_tiles,
        'height_tiles': height_tiles,
        'total_tiles': len(tile_pal_ids),
        'palettes': pal_rgb,
        'tile_assignments': assignments,
    }

    Path(output_path).write_text(json.dumps(result, indent=2))


def _write_verify_png(palettes, indexed_tiles, tile_pal_ids, output_path,
                      width_tiles, height_tiles, tile_size):
    """Save verification PNG showing palette-reduced output."""
    from PIL import Image

    w = width_tiles * tile_size
    h = height_tiles * tile_size
    img = Image.new('RGB', (w, h), (0, 0, 0))
    px = img.load()

    # Build palette RGB lookup
    pal_rgb = []
    for pal in palettes:
        pal_rgb.append([bgr555_to_rgb(c) for c in pal])

    n_tiles = len(tile_pal_ids)
    for i in range(n_tiles):
        row = i // width_tiles
        col = i % width_tiles
        tile = indexed_tiles[i]
        pal_id = int(tile_pal_ids[i])
        colors = pal_rgb[pal_id]

        for ty in range(tile_size):
            for tx in range(tile_size):
                ci = int(tile[ty, tx])
                rgb = colors[ci] if ci < len(colors) else (255, 0, 255)
                px[col * tile_size + tx, row * tile_size + ty] = rgb

    img.save(output_path)


def main():
    parser = argparse.ArgumentParser(
        description="Tile-aware palette optimizer for SNES graphics")
    parser.add_argument('input', help="Input PNG image")
    parser.add_argument('--output', '-o', help="Output .pal file path")
    parser.add_argument('--json', dest='json_output', help="Output JSON file path")
    parser.add_argument('--palettes', '-p', type=int, default=DEFAULT_NUM_PALETTES,
                        help=f"Number of sub-palettes (default: {DEFAULT_NUM_PALETTES})")
    parser.add_argument('--colors', '-c', type=int, default=DEFAULT_COLORS_PER_PALETTE,
                        help=f"Colors per sub-palette (default: {DEFAULT_COLORS_PER_PALETTE})")
    parser.add_argument('--transparent', default='000000',
                        help="Transparent color in hex (default: 000000)")
    parser.add_argument('--tile-size', type=int, default=DEFAULT_TILE_SIZE,
                        help=f"Tile size in pixels (default: {DEFAULT_TILE_SIZE})")
    parser.add_argument('--verbose', '-v', action='store_true',
                        help="Print per-tile assignment info")
    parser.add_argument('--verify', action='store_true',
                        help="Save verification PNG showing palette-reduced output")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format='%(levelname)s: %(message)s',
    )

    if not args.output and not args.json_output and not args.verify:
        parser.error("At least one output required: --output, --json, or --verify")

    # Parse transparent color
    try:
        tc = args.transparent.lstrip('#')
        r, g, b = int(tc[0:2], 16), int(tc[2:4], 16), int(tc[4:6], 16)
        trans = rgb_to_bgr555(r, g, b)
    except (ValueError, IndexError):
        log.error("Invalid --transparent color: %s (use 6-digit hex, e.g. 000000)", args.transparent)
        sys.exit(1)

    # Load image
    log.info("Loading %s...", args.input)
    snes_tiles, w_px, h_px, w_tiles, h_tiles = _load_png_as_tiles(
        args.input, args.tile_size)
    n_tiles = snes_tiles.shape[0]
    log.info("Image: %dx%d (%dx%d tiles, %d total)", w_px, h_px, w_tiles, h_tiles, n_tiles)

    # Run optimizer
    log.info("Optimizing %d palettes x %d colors...", args.palettes, args.colors)
    palettes, indexed_tiles, tile_pal_ids = build_palettes_tileaware(
        snes_tiles,
        num_palettes=args.palettes,
        colors_per_palette=args.colors,
        trans_color=trans,
    )

    # Summary
    pals_used = sum(1 for p in palettes if any(c != trans for c in p[1:]))
    log.info("Palettes used: %d/%d", pals_used, args.palettes)

    if args.verbose:
        from collections import Counter
        counts = Counter(int(p) for p in tile_pal_ids)
        for pid in sorted(counts):
            log.info("  Palette %d: %d tiles", pid, counts[pid])

    # Write outputs
    if args.output:
        nbytes = _write_pal_file(palettes, args.output)
        log.info("Wrote %s (%d bytes)", args.output, nbytes)

    if args.json_output:
        _write_json_output(palettes, tile_pal_ids, args.json_output, w_tiles, h_tiles)
        log.info("Wrote %s", args.json_output)

    if args.verify:
        verify_path = Path(args.input).with_suffix('.verify.png')
        if args.output:
            verify_path = Path(args.output).with_suffix('.verify.png')
        _write_verify_png(palettes, indexed_tiles, tile_pal_ids, verify_path,
                          w_tiles, h_tiles, args.tile_size)
        log.info("Wrote verification: %s", verify_path)


if __name__ == '__main__':
    main()

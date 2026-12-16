"""Exercise the video CLI and MSU-1 writer without Daphne media or a ROM."""

import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS.parent))
from converter.preview import reconstruct_image


class VideoPipelineTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        # paths.py resolves all input and output paths relative to tools/.
        (self.root / "tools").mkdir()
        for script in TOOLS.glob("*.py"):
            shutil.copy2(script, self.root / "tools")
        self.chapter = self.root / "data/chapters/test"
        self.chapter.mkdir(parents=True)
        (self.chapter / "chapter.id.0").touch()
        (self.root / "data/events").mkdir()
        (self.root / "data/events/test.xml").write_text("<chapter/>")

    def generate(self, *options):
        result = subprocess.run(
            [sys.executable, "tools/generate_msu_data.py", "--skip-extract",
             "--skip-audio", "--workers", "1", *options],
            cwd=self.root, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return (self.root / "distribution/SuperDragonsLairArcade.msu").read_bytes()

    def decode_first_frame(self, data):
        self.assertEqual(data[:6], b"S-MSU1")
        self.assertEqual(struct.unpack_from("<BBH", data, 27), (5, 24, 1))
        chapter, = struct.unpack_from("<I", data, 32)
        # One frame plus the two copies appended by the chapter writer.
        self.assertEqual(data[chapter:chapter + 4], b"\x00\x03\x00\x00")
        first, second, third = struct.unpack_from("<III", data, chapter + 4)
        frame_id, sizes = struct.unpack_from("<HI", data, first)
        self.assertEqual(frame_id, 0)
        map_words = sizes & 0x7ff
        tiles = (sizes >> 11) & 0x7ff
        colors = (sizes >> 22) & 0xff
        self.assertEqual(map_words, 32 * 20)
        self.assertTrue(1 <= tiles <= 512)
        self.assertTrue(16 <= colors <= 128 and colors % 16 == 0)
        start = first + 6
        tile_start = start + 2 * map_words
        palette_start = tile_start + 32 * tiles
        self.assertEqual(palette_start + 2 * colors, second)
        self.assertEqual(second - first, third - second)
        self.assertEqual(third + (second - first), len(data))
        tilemap = data[start:tile_start]
        entries = np.frombuffer(tilemap, dtype="<u2")
        self.assertLess(int((entries & 0x3ff).max()), tiles)
        self.assertLess(int(((entries >> 10) & 7).max()), colors // 16)
        return reconstruct_image(data[tile_start:palette_start], tilemap,
                                 data[palette_start:second])

    def test_round_trip_and_quality_cache(self):
        # 640 distinct tiles, even with mirrors. Each 10-bit pattern has a
        # one-pixel neighbor so the 512-tile limit should cost very little.
        tiles = np.zeros((640, 8, 8), dtype=np.uint8)
        tiles[:, 0, 0] = 2
        tiles[:, 4:] = 3
        bits = (np.arange(640)[:, None] >> np.arange(10)) & 1
        tiles[:, 1:3, 1:6] = bits.reshape(640, 2, 5)
        indices = tiles.reshape(20, 32, 8, 8).transpose(0, 2, 1, 3).reshape(160, 256)
        colors = np.array([[255, 0, 0], [0, 255, 0], [255, 255, 0], [0, 0, 255]],
                          dtype=np.uint8)
        source = Image.fromarray(colors[indices])
        source.save(self.chapter / "00001.gfx_video.png")

        # A leftover frame from a longer extraction must not enter the MSU.
        (self.chapter / "00002.gfx_video.tiles").write_bytes(bytes(32))
        initial = self.generate()
        decoded = self.decode_first_frame(initial)
        self.assertLess(np.abs(decoded - np.asarray(source)).mean(), 3)

        tile_file = self.chapter / "00001.gfx_video.tiles"
        first_write = tile_file.stat().st_mtime_ns
        self.assertEqual(self.generate(), initial)
        self.assertEqual(tile_file.stat().st_mtime_ns, first_write)

        # A matching tile count alone doesn't prove a cached frame is usable.
        tile_file.with_suffix(".palette").unlink()
        self.assertEqual(self.generate(), initial)

        tile_file.write_bytes(b"truncated")
        self.assertEqual(self.generate(), initial)

        gray = self.decode_first_frame(self.generate("--grayscale"))
        self.assertLess(np.abs(gray - np.asarray(source.convert("L"))[:, :, None]).mean(), 5)
        np.testing.assert_array_equal(gray[:, :, 0], gray[:, :, 1])
        np.testing.assert_array_equal(gray[:, :, 0], gray[:, :, 2])


if __name__ == "__main__":
    unittest.main()

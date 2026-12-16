"""Video quality regressions using synthetic pixels and the README source panels."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT))

import generate_msu_data as video
import numpy as np
from PIL import Image
from converter.preview import reconstruct_image


class VideoQualityTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.frame = Path(temp.name) / 'frame.png'

    def encode(self, source, **options):
        Image.fromarray(source).save(self.frame)
        success, message = video.convert_frame_superfamiconv(self.frame, **options)
        self.assertTrue(success, message)
        tiles, tilemap, palette = [self.frame.with_suffix(ext).read_bytes()
                                   for ext in ('.tiles', '.tilemap', '.palette')]
        self.assertLessEqual(len(tiles), 32 * options.get('max_tiles', 512))
        self.assertEqual(len(tilemap), 1280)
        h, w = source.shape[:2]
        return reconstruct_image(tiles, tilemap, palette, w, h)

    def test_shared_palette_order_and_opaque_black(self):
        # Two solid tiles share the same pattern and reference different palettes.
        rgb = np.zeros((8, 16, 3), dtype=np.uint8)
        rgb[:, :8, 0] = 255
        rgb[:, 8:, 2] = 255
        rgb[0, ::8] = 0
        red, blue = [0, 31] + [0] * 14, [0, 31 << 10] + [0] * 14
        for palettes in ([red, blue], [blue, red]):
            for method in ('none', 'ordered', 'floyd-steinberg'):
                with self.subTest(first=palettes[0][1], dither=method):
                    decoded = self.encode(rgb, shared_palette=palettes, num_palettes=2,
                                          dither_method=method, max_tiles=1)
                    np.testing.assert_array_equal(decoded, rgb)
                    # Black is index 2, not the transparent index 0.
                    self.assertEqual(self.frame.with_suffix('.tiles').read_bytes()[:2],
                                     bytes([0x7f, 0x80]))

    def test_dithering_uses_fractional_source_shades(self):
        # 4/255 is almost halfway between black and SNES red level 1.
        # Rounding to 5 bits before dithering turns the entire tile black.
        rgb = np.zeros((8, 8, 3), dtype=np.uint8)
        rgb[:, :, 0] = 4
        palette = [[0, 0, 1] + [0] * 13]
        for method in ('ordered', 'floyd-steinberg'):
            with self.subTest(method=method):
                decoded = self.encode(rgb, shared_palette=palette, num_palettes=1,
                                      dither_method=method)
                self.assertAlmostEqual(float(decoded[:, :, 0].mean()), 4.0, delta=0.5)
                self.assertEqual(decoded[:, :, 1:].max(), 0)

    def test_chapter_palette_preserves_static_background(self):
        # A moving solid patch changes the order in which the colors appear.
        files = []
        for column in (0, 8, 16):
            rgb = np.zeros((16, 32, 3), dtype=np.uint8)
            rgb[:, :, 2] = 255
            rgb[:8, column:column+8] = [255, 0, 0]
            path = self.frame.parent / f'{column:03d}.gfx_video.png'
            Image.fromarray(rgb).save(path)
            files.append(path)
        for method in ('tileaware', 'kmeans'):
            palette = video.compute_chapter_palette(files, 2, False, method)
            for path in files:
                with Image.open(path) as image:
                    source = np.asarray(image)
                decoded = self.encode(source, shared_palette=palette, num_palettes=2)
                np.testing.assert_array_equal(decoded, source)

    def test_mirror_flags_and_palette_ids(self):
        tile = np.ones((8, 8), dtype=np.uint8)
        tile[1, 2] = 2
        pixels = np.hstack([tile, tile[:, ::-1], tile[::-1], tile[::-1, ::-1]])
        tiles, tilemap = video.encode_tiles_4bpp(pixels, np.arange(4), 32, 8)
        self.assertEqual(len(tiles), 32)
        np.testing.assert_array_equal(np.frombuffer(tilemap, '<u2'), [0, 0x4400, 0x8800, 0xcc00])
        palettes = np.zeros((4, 16), dtype='<u2')
        palettes[:, 2] = [31, 31 << 5, 31 << 10, 0x7fff]
        decoded = reconstruct_image(tiles, tilemap, palettes.tobytes(), 32, 8)
        expected = np.zeros_like(decoded)
        expected[1, 2, 0] = expected[1, 13, 1] = expected[6, 18, 2] = 255
        expected[6, 29] = 255
        np.testing.assert_array_equal(decoded, expected)

    def test_reduction_accounts_for_every_palette_using_a_pattern(self):
        # Indices 1 and 2 look alike under palette 0, but are opposites under 1.
        # Keeping the pattern shared by both palettes avoids a white flash.
        indices = np.repeat([[1, 2, 2]], 8, axis=1).repeat(8, axis=0).astype(np.uint8)
        tiles, tilemap = video.encode_tiles_4bpp(indices, [0, 0, 1], 24, 8)
        palettes = np.zeros((2, 16), dtype='<u2')
        palettes[0, 2] = 1
        palettes[1, 1] = 0x7fff
        tile_path, map_path, pal_path = [self.frame.with_suffix(ext)
                                         for ext in ('.tiles', '.tilemap', '.palette')]
        tile_path.write_bytes(tiles)
        map_path.write_bytes(tilemap)
        pal_path.write_bytes(palettes.tobytes())
        video.reduce_tiles(tile_path, map_path, pal_path, max_tiles=1)
        decoded = reconstruct_image(tile_path.read_bytes(), map_path.read_bytes(),
                                    pal_path.read_bytes(), 24, 8)
        self.assertEqual(len(tile_path.read_bytes()), 32)
        self.assertEqual(decoded[:, 16:].max(), 0)
        self.assertLess(decoded[:, :8].max(), 9)

    def test_source_panel_quality(self):
        # Left panels use exact 3x nearest-neighbor pixels, below a 22px title.
        # Previous defaults at a01d0b0 had RGB RMSE 11.13, 9.37 and 13.22.
        for scene, limit in (('gg', 7.4), ('snkr', 5.8), ('thrn', 9.3)):
            with self.subTest(scene=scene):
                path = ROOT / 'docs/images' / f'palette_comparison_{scene}_enter_room.png'
                with Image.open(path) as image:
                    panel = np.asarray(image.convert('RGB'))[22:, :768]
                source = panel[::3, ::3]
                np.testing.assert_array_equal(panel, source.repeat(3, 0).repeat(3, 1))
                decoded = self.encode(source)
                error = np.sqrt(np.mean((source - decoded) ** 2))
                self.assertLess(error, limit)


if __name__ == '__main__':
    unittest.main()

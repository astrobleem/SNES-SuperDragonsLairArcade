#!/usr/bin/env python3
"""Opt-in Snes9x integration test for the built ROM. Requires NumPy and a libretro core.

    python tools/check_snes_prompts.py /path/to/snes9x_libretro.so [--root BUILD_ROOT]

The only state injection selects a starting script at the menu. The game then
handles all inputs, video timing, sprites and transitions. No game media needed.
"""
import argparse
import ctypes as c
import os
from pathlib import Path
import re
import struct
import sys
import tempfile

import numpy as np

GAME = 'SuperDragonsLairArcade'
UP, DOWN, LEFT, RIGHT, SWORD = 4, 5, 6, 7, 8  # libretro joypad IDs
PROMPTS = {
    'JOY_DIR_LEFT': (LEFT, 60, 80), 'JOY_DIR_RIGHT': (RIGHT, 160, 80),
    'JOY_DIR_UP': (UP, 110, 36), 'JOY_DIR_DOWN': (DOWN, 110, 156),
    'JOY_BUTTON_A': (SWORD, 120, 80),
}
# Source, key, observed frame, next chapter, latest safe entry, next key/frame, destination.
TRANSITIONS = [
    ('ccr_enter_room', UP, 60, 'ccr_seq3', 11, SWORD, 15, 'ccr_seq4'),
    ('ccr_enter_room', UP, 80, 'ccr_seq3', 11, SWORD, 15, 'ccr_seq4'),
    ('ccr_seq2', UP, 80, 'ccr_seq3', 11, SWORD, 15, 'ccr_seq4'),
    ('lzkg_seq8', UP, 47, 'lzkg_seq9', 20, SWORD, 27, 'lzkg_seq10'),
    ('lzkg_seq8', SWORD, 47, 'lzkg_seq9', 20, SWORD, 27, 'lzkg_seq10'),
    ('rk_enter_room', RIGHT, 98, 'rk_seq3', 10, LEFT, 16, 'rk_seq4'),
    ('rk_seq2', RIGHT, 98, 'rk_seq3', 10, LEFT, 16, 'rk_seq4'),
    ('vest_enter_room', RIGHT, 69, 'vest_stagger', 0, RIGHT, 12, 'vest_exit_room'),
    ('cwbt_enter_room', UP, 49, 'cwbt_seq3', 0, UP, 12, 'cwbt_seq4'),
    ('ecag_enter_room', UP, 54, 'ecag_seq3', 0, UP, 4, 'ecag_seq4'),
    ('thrn_enter_room', RIGHT, 63, 'thrn_first_jump', 0, UP, 8, 'thrn_second_jump'),
    ('tntr_jmp_weap_rack', RIGHT, 31, 'tntr_jump_to_door', 11, DOWN, 13, 'tntr_jump_to_stairs'),
    ('gg_kills_first_goon', RIGHT, 40, 'gg_climbs_stairs', 0, UP, 43, 'gg_kill_upper_goons'),
    ('gg_kills_first_goon', RIGHT, 40, 'gg_climbs_stairs', 0, SWORD, 43, 'gg_kill_upper_goons'),
]


def make_media(folder, chapters, title):
    """Reuse one contiguous sequence of full-size blue frames for every chapter."""
    lengths, names, prompts = {}, {}, []
    for marker in sorted(chapters.glob('*/chapter.id.*')):
        chapter, index = marker.parent.name, int(marker.suffix[1:])
        names[index] = chapter
        for line in (marker.parent / 'chapter.data').read_text().splitlines():
            if not line.strip().startswith('.dw Event.'):
                continue
            event, start, end, _, target, key, flags = line.split(', ')
            start, end = int(start[1:], 16), int(end[1:], 16)
            if 'Event.chapter.' in event:
                lengths[index] = max(3, end + 2)  # Deliberately outlast the event clock.
            if 'Event.direction_generic.' in event and key != '0' and not int(flags) & 2:
                prompts.append((chapter, key, start, end, target))
    count = len(lengths)
    if not prompts or sorted(lengths) != list(range(count)):
        raise ValueError(f'Build the ROM and chapter tables first: {chapters}')
    with (folder / f'{GAME}.msu').open('wb') as f:
        f.write(struct.pack('<6s21sBBHx', b'S-MSU1', title, 5, 24, count))
        f.seek(32 + count * 4)
        data = f.tell() + 4 * (count + sum(lengths.values()))
        table = []
        for i in range(count):
            table.append(f.tell())
            n = lengths[i]
            f.write(struct.pack('<BHB', i & 255, n, 0))
            f.write(struct.pack(f'<{n}I', *(data + j * 17926 for j in range(n))))
        for j in range(max(lengths.values())):
            f.write(struct.pack('<HI', j, 640 | (512 << 11) | (128 << 22)))
            f.write(bytes(1280) + bytes([255, 0]) * 8 + bytes(16384 - 16 + 2))
            f.write(struct.pack('<H', 0x2400 + (j % 8) * 32) + bytes(252))
        f.seek(32)
        f.write(struct.pack(f'<{count}I', *table))
    silent = folder / f'{GAME}-900.pcm'
    with silent.open('wb') as f:
        f.write(b'MSU1' + bytes(4))
        f.truncate(8 + 44100 * 4 * 300)
    for i in range(count):
        os.link(silent, folder / f'{GAME}-{i}.pcm')
    return names, prompts


class GameInfo(c.Structure):
    _fields_ = [('path', c.c_char_p), ('data', c.c_void_p), ('size', c.c_size_t), ('meta', c.c_char_p)]


class Runner:
    def __init__(self, core_path, build, folder, rom):
        self.sym = {n: int(a, 16) for a, n in re.findall(
            r'^[0-9a-fA-F]+:([0-9a-fA-F]+) (\S+)', (build / f'{GAME}.sym').read_text(), re.M)}
        self.key = self.frame = None
        core = self.core = c.CDLL(str(core_path))
        self.callbacks = []
        ptr, ui, size = c.c_void_p, c.c_uint, c.c_size_t

        def register(name, fn, *types):
            callback = c.CFUNCTYPE(*types)(fn)
            self.callbacks.append(callback)  # Keep native callbacks alive.
            getattr(core, 'retro_set_' + name)(callback)

        # RGB565, input descriptors, no-game support and controller metadata.
        register('environment', lambda cmd, data: cmd in (10, 11, 18, 35, 36), c.c_bool, ui, ptr)
        register('video_refresh', self.video, None, ptr, ui, ui, size)
        register('audio_sample', lambda l, r: None, None, c.c_int16, c.c_int16)
        register('audio_sample_batch', lambda p, n: n, size, ptr, size)
        register('input_poll', lambda: None, None)
        register('input_state', lambda p, d, i, b: int(p == 0 and b == self.key), c.c_int16, ui, ui, ui, ui)
        core.retro_init()
        self.buf = c.create_string_buffer(rom)
        info = GameInfo(os.fsencode(folder / f'{GAME}.sfc'), c.addressof(self.buf), len(rom), None)
        core.retro_load_game.restype = c.c_bool
        if not core.retro_load_game(c.byref(info)) or core.retro_get_region() != 0:
            raise RuntimeError('Expected a loaded NTSC ROM')
        core.retro_get_memory_data.restype = ptr
        core.retro_get_memory_size.restype = core.retro_serialize_size.restype = size
        if core.retro_get_memory_size(2) != 131072:
            raise RuntimeError('Snes9x did not expose SNES system RAM')
        self.ram = (c.c_uint8 * 131072).from_address(core.retro_get_memory_data(2))
        core.retro_serialize.restype = core.retro_unserialize.restype = c.c_bool

    def video(self, data, width, height, pitch):
        if data:
            pixels = (c.c_uint16 * (height * pitch // 2)).from_address(data)
            self.frame = np.ctypeslib.as_array(pixels).reshape(height, -1)[:, :width].copy()

    def word(self, address):
        return struct.unpack_from('<H', self.ram, address & 0x1ffff)[0]

    def score(self):
        for slot in range(self.sym['OopStack'], self.sym['OopStackEnd'], self.sym['oopStackObj.length']):
            if self.word(slot) & 0xff80 == (self.sym['OBJID.Player'] << 8) | 0x80:
                return self.word(self.word(slot + 8) + 28)  # Player.score follows iteratorStruct.
        raise RuntimeError('Missing player object')

    def run(self, key=None):
        self.key = key
        self.core.retro_run()
        error = self.word(self.sym['excErr'])
        if error not in (0, 0x5555):
            raise RuntimeError(f'ROM exception {error:#x}')

    def save_menu(self):
        for i in range(689):
            self.run(SWORD if i < 240 and i % 30 == 14 else
                     {640: UP, 652: SWORD, 664: UP, 676: SWORD, 688: SWORD}.get(i))
        self.pointer = bytes(self.ram).find(struct.pack('<H', self.sym['intr_start_alive']), 0, 0x600)
        self.size = c.c_size_t(self.core.retro_serialize_size())
        self.state = c.create_string_buffer(self.size.value)
        if self.pointer < 0 or not self.core.retro_serialize(self.state, self.size):
            raise RuntimeError('Could not capture the menu launch state')

    def chapter(self):
        return self.names[self.word(self.sym['GLOBAL.currentChapter'])]

    def clock(self):
        return self.word(self.sym['GLOBAL.currentFrame'])

    def start(self, name):
        if not self.core.retro_unserialize(self.state, self.size):
            raise RuntimeError('Could not restore menu')
        struct.pack_into('<H', self.ram, self.pointer, self.sym[name])
        for _ in range(90):
            self.run()
            if self.chapter() == name:
                return
        raise RuntimeError(f'Failed to enter {name}')

    def check_video(self):
        # Use an interval without HUD or arrows. Each test frame has a unique
        # shade in an eight-frame loop, so we can see clipping and stale frames.
        self.start('firm_enter_room')
        last = None
        changes = []
        for tick in range(150):
            self.run()
            if self.clock() < 15:
                continue
            video = self.frame[26:186, :]
            color = int(video[0, 0])
            if (video.shape != (160, 256) or not np.all(video == color)
                    or self.frame[:26].any() or self.frame[186:].any()):
                raise RuntimeError(f'Clipped or torn NTSC picture at tick {tick}')
            # RGB565 with the SNES five-bit green field shifted left one.
            if color not in range(9, 9 + 8 * 64, 64):
                raise RuntimeError(f'Unexpected video color {color:#06x}')
            if color != last:
                if last is not None:
                    if color != 9 + (last - 9 + 64) % 512:
                        raise RuntimeError(f'Skipped video frame at tick {tick}')
                    changes.append(tick)
                last = color
        holds = np.diff(changes)
        if (len(holds) < 35 or not np.all(np.isin(holds, [2, 3]))
                or not np.all(holds[:-1] + holds[1:] == 5)):
            raise RuntimeError(f'Unexpected NTSC frame cadence: {changes}')
        print('Video: 256x160, full frame and NTSC cadence passed', file=sys.stderr)

    def press(self, button, at, show_from=None, x=0, y=0):
        source, seen = self.chapter(), False
        for _ in range(3 * at + 30):
            frame = self.clock()
            if self.chapter() != source or frame > at:
                raise RuntimeError(f'Missed frame {at} at {self.chapter()} frame {frame}')
            if show_from is not None and frame >= show_from and not seen:
                patch = self.frame[y-3:y+34, x-3:x+34]
                red, green, blue = patch >> 11, (patch >> 5) & 63, patch & 31
                # Allow for the opening brightness ramp when the first cue starts at 0.
                if button == SWORD:
                    seen = np.count_nonzero((red >= 8) & (green >= 15) & (blue >= 8)) >= 15
                else:
                    seen = np.count_nonzero((red >= 10) & (red >= blue * 2) & (green <= red)) >= 120
            if frame == at:
                break
            self.run()
        if self.clock() != at or (show_from is not None and not seen):
            raise RuntimeError(f'Missing prompt at ({x}, {y}) by frame {at}')
        previous = self.score() if source == 'intr_castle_exterior' and button == SWORD else None
        for i in range(15):
            self.run(button if i < 2 else None)
            if self.chapter() != source:
                return self.chapter()
        if previous is not None and self.score() > previous:
            return 'none'
        raise RuntimeError(f'No transition or score after pressing {button} at {at}')

    def test(self, case):
        self.start(case[0])
        if len(case) == 5:
            source, key, start, end, expected = case
            button, x, y = PROMPTS[key]
            actual = self.press(button, (start + end) // 2, start, x, y)
        else:
            source, button, frame, target, limit, button2, frame2, expected = case
            actual = self.press(button, frame)
            if actual != target or self.clock() > limit:
                raise RuntimeError(f'Entered {actual} at {self.clock()}, expected {target} by {limit}')
            actual = self.press(button2, frame2)
        if actual != expected:
            raise RuntimeError(f'Expected {expected}, got {actual}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('core', type=Path)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    chapters = args.root / 'data/chapters'
    failed = 0
    with tempfile.TemporaryDirectory() as tmp:
        build = args.root / 'build'
        rom = (build / f'{GAME}.sfc').read_bytes()
        names, prompts = make_media(Path(tmp), chapters, rom[0xffc0:0xffd5])
        runner = Runner(args.core.resolve(), build, Path(tmp), rom)
        try:
            runner.names = names
            runner.save_menu()
            runner.check_video()
            for category, cases in [('prompts', prompts), ('transitions', TRANSITIONS)]:
                errors = 0
                for case in cases:
                    try:
                        runner.test(case)
                    except RuntimeError as e:
                        print('FAIL', case, e, file=sys.stderr)
                        errors += 1
                print(f'{category}: {len(cases) - errors}/{len(cases)} passed', file=sys.stderr)
                failed += errors
        finally:
            runner.core.retro_unload_game()
            runner.core.retro_deinit()
    return int(failed > 0)


if __name__ == '__main__':
    sys.exit(main())

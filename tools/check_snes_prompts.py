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

import move_hud as art

GAME = 'SuperDragonsLairArcade'
UP, DOWN, LEFT, RIGHT, SWORD = 4, 5, 6, 7, 8  # libretro joypad IDs
PROMPTS = {
    'JOY_DIR_LEFT': LEFT, 'JOY_DIR_RIGHT': RIGHT, 'JOY_DIR_UP': UP,
    'JOY_DIR_DOWN': DOWN, 'JOY_BUTTON_A': SWORD,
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


def rgb565(ink):
    # Ignore Snes9x's additional low green bit, absent on the SNES.
    colors = np.frombuffer(art.palettes(), '<u2').reshape(-1, 16)[ink]
    return ((colors & 31) << 11) | ((colors & 992) << 1) | (colors >> 10)


def cue_pixels(image):
    # Each centered cue occupies at most 40x24. Keep the blank margins so
    # an extra or half-erased sprite also fails the comparison.
    pixels = np.zeros((24, 40), dtype='uint16')
    left = (40 - len(image[0])) // 2
    pixels[:, left:40-left] = rgb565(art.GOLD)[image]
    return pixels


CUES = {key: cue_pixels(art.arrow(turn)) for turn, key in enumerate(
    ('JOY_DIR_UP', 'JOY_DIR_RIGHT', 'JOY_DIR_DOWN', 'JOY_DIR_LEFT'))}
CUES['JOY_BUTTON_A'] = cue_pixels(art.sword())
CUES['UP_LEFT'] = cue_pixels(art.pair(art.arrow(3)))
CUES['UP_RIGHT'] = cue_pixels(art.pair(art.arrow(1)))
CUES['UP_SWORD'] = cue_pixels(art.pair(art.sword(False)))


def meter(frame):
    # Sample ink 2 from each mirrored tick in depletion order. Active ticks
    # change from blue to red at four remaining. Spent ticks must stay dim.
    row = frame[12] & 0xffdf
    ticks = np.column_stack((row[100:68:-4], row[155:187:4])).ravel()
    dim = rgb565(art.DIM)[2]
    left = np.count_nonzero(ticks != dim)
    active = rgb565(art.SKY if left >= 5 else art.RUBY)[2]
    if not (np.all(ticks[:left] == active) and np.all(ticks[left:] == dim)):
        raise RuntimeError(f'Incorrect meter shape or colors: {ticks}')
    return left


def check_countdown(levels):
    if (not levels or levels[0] < 10 or levels[-1] > 4 or len(set(levels)) < 6
            or any(a < b for a, b in zip(levels, levels[1:]))):
        raise RuntimeError(f'Expected a shrinking meter down to red, got {levels}')


def banner_visible(frame, text):
    # Match the centered letters even when dimmed. Keep the space above and
    # below them clear of stale meter pixels or a second pause title.
    left = 128 - 4 * len(text)
    letters = np.hstack([art.letter(art.FONT[ch]) for ch in text])
    return (not frame[:11, 68:188].any() and not frame[19:26, 68:188].any()
            and np.array_equal(frame[11:19, left:256-left] != 0, letters != 0))


def check_number(frame, x, y, text):
    tiles = np.hstack([art.letter(art.FONT[ch]) for ch in text])
    expected = rgb565(art.IVORY)[tiles]
    actual = frame[y:y+8, x:x+8*len(text)] & 0xffdf
    if not np.array_equal(actual, expected):
        raise RuntimeError(f'Expected visible HUD digits {text} at {x}, {y}')


def check_header(frame, room, score, lives):
    check_number(frame, 50, 6, f'{room:02d}')
    check_number(frame, 190, 18, f'{score * 1000:07d}')
    # Each full or depleted heart uses ink 2 on its second row.
    hearts = frame[19, 14:68:9] & 0xffdf
    expected = [rgb565(art.RUBY if i < lives else art.DIM)[2] for i in range(6)]
    if not np.array_equal(hearts, expected):
        raise RuntimeError(f'Expected {lives} live hearts, got {hearts}')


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
        # Use an interval without a move. Each test frame has a unique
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
                    or self.frame[:26, 68:188].any() or self.frame[186:].any()):
                raise RuntimeError(f'Clipped or torn NTSC picture at tick {tick}')
            # RGB565 with the SNES five-bit green field shifted left one.
            if color not in range(9, 9 + 8 * 64, 64):
                raise RuntimeError(f'Unexpected video color {color:#06x}')
            if tick == 100:
                check_header(self.frame, 1, 0, 6)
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

    def visible(self, key):
        # Match the actual glyph even during a chapter's brightness ramp.
        return np.array_equal(self.frame[2:26, 108:148] != 0, CUES[key] != 0)

    def check_hud(self):
        # A hidden trap precedes the valid UP. It must never show an arrow.
        self.start('firm_seq3')
        levels = []
        for _ in range(180):
            self.run()
            frame = self.clock()
            if self.chapter() != 'firm_seq3':
                break
            if frame < 27 and self.frame[:26, 68:188].any():
                raise RuntimeError(f'Hidden trap displayed a prompt at {frame}')
            if 30 <= frame < 50:
                if not np.array_equal(self.frame[2:26, 108:148] & 0xffdf, CUES['JOY_DIR_UP']):
                    raise RuntimeError(f'Wrong UP colors or geometry at {frame}')
                video = self.frame[26:186]
                if not np.all(video == video[0, 0]):
                    raise RuntimeError(f'Prompt obscures the movie at frame {frame}')
                levels.append(meter(self.frame))
            if frame >= 50:
                break
        check_countdown(levels)

        # In the rapid sequences the overlap lasts just one movie frame.
        # Allow the OBJ DMA one frame to present that pair to the PPU.
        for name, first, second, pair, start, end in (
                ('gg_climbs_stairs', 'JOY_DIR_UP', 'JOY_BUTTON_A', 'UP_SWORD', 36, 51),
                ('cwbt_seq3', 'JOY_DIR_UP', 'JOY_DIR_LEFT', 'UP_LEFT', 22, 27),
                ('ugr_second_rapids', 'JOY_DIR_LEFT', 'JOY_DIR_UP', 'UP_LEFT', 44, 45),
                ('ugr_third_rapids', 'JOY_DIR_RIGHT', 'JOY_DIR_UP', 'UP_RIGHT', 43, 44)):
            self.start(name)
            seen = False
            for _ in range(180):
                self.run()
                if self.chapter() != name:
                    break
                frame = self.clock()
                if start - 6 <= frame < start and not self.visible(first):
                    raise RuntimeError(f'{name} frame {frame}: expected {first} alone')
                if start <= frame <= end and self.visible(pair):
                    seen = True
                if frame >= end + 4:
                    if not self.visible(second):
                        raise RuntimeError(f'{name} frame {frame}: expected {second} alone')
                    break
            if not seen:
                raise RuntimeError(f'{name}: missing paired prompt {pair}')

        # Three disjoint LEFT windows with lethal gaps between them.
        self.start('fplr_seq3')
        checked = set()
        for _ in range(135):
            self.run()
            frame = self.clock()
            if self.chapter() != 'fplr_seq3':
                break
            if frame in (5, 12, 20, 29, 37):
                active = frame in (5, 20, 37)
                if ((active and not self.visible('JOY_DIR_LEFT'))
                        or (not active and self.frame[:26, 68:188].any())):
                    raise RuntimeError(f'Incorrect LEFT window at frame {frame}')
                checked.add(frame)
        if len(checked) != 5:
            raise RuntimeError('Skipped a LEFT window or gap')
        print('HUD countdown, hidden trap, paired cues and repeated prompt clearing passed', file=sys.stderr)

    def check_pause(self):
        self.start('firm_seq3')
        for _ in range(140):
            self.run()
            if self.clock() == 33 and self.visible('JOY_DIR_UP'):
                break
        else:
            raise RuntimeError('Missing UP before pause')
        self.run(3)  # libretro Start
        for _ in range(20):
            self.run()
        if not banner_visible(self.frame, 'PAUSED'):
            raise RuntimeError('Missing or overlapping pause banner')
        frozen = self.clock()
        self.run(UP)
        for _ in range(12):
            self.run()
        if (self.chapter() != 'firm_seq3' or self.clock() != frozen
                or self.visible('JOY_DIR_UP')):
            raise RuntimeError('Paused UP cue remained visible or accepted input')
        self.run(3)
        for _ in range(12):
            self.run()
        if self.clock() <= frozen or not self.visible('JOY_DIR_UP'):
            raise RuntimeError('Resume failed to restore the prompt and clock')
        for tick in range(12):
            self.run(UP if tick == 0 else None)
            if banner_visible(self.frame, 'GOOD'):
                break
        else:
            raise RuntimeError('Missing success feedback on UP')
        print('Pause, prompt restoration and success feedback passed', file=sys.stderr)

    def press(self, button, at, show_from=None, key=None):
        source, seen = self.chapter(), False
        for _ in range(3 * at + 30):
            frame = self.clock()
            if self.chapter() != source or frame > at:
                raise RuntimeError(f'Missed frame {at} at {self.chapter()} frame {frame}')
            if show_from is not None and frame >= show_from and not seen:
                seen = self.visible('UP_SWORD' if source == 'gg_climbs_stairs'
                                    and key == 'JOY_BUTTON_A' else key)
            if frame == at:
                break
            self.run()
        if self.clock() != at or (show_from is not None and not seen):
            raise RuntimeError(f'Missing {key} in HUD by frame {at}')
        previous = self.score() if source == 'intr_castle_exterior' and button == SWORD else None
        for i in range(15):
            self.run(button if i < 2 else None)
            if self.chapter() != source:
                return self.chapter()
        if previous is not None and self.score() > previous:
            if self.visible('JOY_BUTTON_A'):
                raise RuntimeError('Sword did not clear after award')
            return 'none'
        raise RuntimeError(f'No transition or score after pressing {button} at {at}')

    def test(self, case):
        self.start(case[0])
        if len(case) == 5:
            source, key, start, end, expected = case
            actual = self.press(PROMPTS[key], (start + end) // 2, start, key)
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
            runner.check_hud()
            runner.check_pause()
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

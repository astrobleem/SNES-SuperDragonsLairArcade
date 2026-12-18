#!/usr/bin/env python3
"""Build the Super Don Quix-Ote style move strip for the laserdisc player.

Each layout is a fixed-size low OAM prefix of 8x8 objects. The player
changes only the numeric tiles, heart colors and countdown colors.
"""

from pathlib import Path
import struct
import sys


# A compact arcade alphabet. Bit 6 is the leftmost pixel.
FONT = {
    '0': (62, 99, 103, 107, 115, 99, 62),
    '1': (12, 28, 60, 12, 12, 12, 63),
    '2': (62, 99, 3, 14, 56, 96, 127),
    '3': (62, 99, 3, 30, 3, 99, 62),
    '4': (6, 14, 30, 54, 102, 127, 6),
    '5': (127, 96, 126, 3, 3, 99, 62),
    '6': (30, 48, 96, 126, 99, 99, 62),
    '7': (127, 99, 3, 6, 12, 24, 24),
    '8': (62, 99, 99, 62, 99, 99, 62),
    '9': (62, 99, 99, 63, 3, 6, 60),
    'A': (28, 54, 99, 99, 127, 99, 99),
    'B': (126, 99, 99, 126, 99, 99, 126),
    'C': (62, 99, 96, 96, 96, 99, 62),
    'D': (124, 102, 99, 99, 99, 102, 124),
    'E': (127, 96, 96, 124, 96, 96, 127),
    'F': (127, 96, 96, 124, 96, 96, 96),
    'G': (62, 99, 96, 111, 99, 99, 62),
    'H': (99, 99, 99, 127, 99, 99, 99),
    'I': (63, 12, 12, 12, 12, 12, 63),
    'J': (15, 3, 3, 3, 3, 99, 62),
    'K': (99, 102, 108, 120, 108, 102, 99),
    'L': (96, 96, 96, 96, 96, 96, 127),
    'M': (99, 119, 127, 107, 99, 99, 99),
    'N': (99, 115, 123, 127, 111, 103, 99),
    'O': (62, 99, 99, 99, 99, 99, 62),
    'P': (126, 99, 99, 126, 96, 96, 96),
    'Q': (62, 99, 99, 99, 107, 102, 59),
    'R': (126, 99, 99, 126, 108, 102, 99),
    'S': (62, 99, 96, 62, 3, 99, 62),
    'T': (63, 12, 12, 12, 12, 12, 12),
    'U': (99, 99, 99, 99, 99, 99, 62),
    'V': (99, 99, 99, 99, 54, 28, 8),
    'W': (99, 99, 99, 107, 127, 119, 99),
    'X': (99, 99, 54, 28, 54, 99, 99),
    'Y': (51, 51, 51, 30, 12, 12, 12),
    'Z': (127, 3, 6, 28, 48, 96, 127),
}

GOLD, IVORY, SKY, RUBY, JADE, DIM = range(6)

# The lettering and meter re-use the four leading inks. The other colors
# are common to every palette for the sword, arrow bevels and jewel accents.
INKS = (
    (0xfffee5, 0xffdf59, 0xff9a2b, 0x992333),
    (0xffffff, 0xfff7da, 0xc6dffa, 0x4c418d),
    (0xf1fffe, 0x76ebff, 0x3199f6, 0x2a3983),
    (0xffdfb5, 0xff6960, 0xd92955, 0x681a53),
    (0xecfff7, 0x79ff9c, 0x10c49f, 0x185080),
    (0x626285, 0x393962, 0x2b2341, 0x140d2e),
)
ACCENTS = (0xfffbd3, 0xffdd40, 0xff862d, 0xba312b, 0x601a3a,
           0x9fdfff, 0x3786cf, 0x322979, 0xff4852, 0xd21544, 0xffffff)
HIDDEN = bytes((0, 239, 0, 0))
SIZE = 60 * 4


def palettes():
    result = bytearray()
    for inks in INKS:
        for rgb in (0, *inks, *ACCENTS):
            color = sum(((rgb >> (19 - 8 * c)) & 31) << (5 * c) for c in range(3))
            result.extend(struct.pack('<H', color))
    return result


def letter(rows):
    shades = (1, 2, 2, 2, 3, 3, 3)
    pixels = [[0] * 8 for _ in range(8)]
    for y, row in enumerate(rows):
        for x in range(7):
            if row & (64 >> x):
                pixels[y + 1][x + 1] = 4
                pixels[y][x] = shades[y]
    return pixels


def shape(rows):
    return [[int(c, 16) for c in row] for row in rows]


def arrow(turn):
    """Rotate the arrow silhouette, keeping the glint on the upper left."""
    mask = [[(3 <= y <= 13 and abs(x - 11) < y-2 and 2 <= x <= 20) or
             (8 <= x <= 14 and 11 <= y <= 19) for x in range(24)]
            for y in range(24)]
    for _ in range(turn):
        mask = list(zip(*mask[::-1]))
    pixels = [[0] * 24 for _ in range(24)]
    for y, row in enumerate(mask):
        for x, mark in enumerate(row):
            if not mark:
                continue
            pixels[y + 1][x + 1] = 9
            if not mask[y - 1][x] or not mask[y][x - 1]:
                color = 1
            elif not mask[y + 1][x] or not mask[y][x + 1]:
                color = 4
            elif not mask[y + 2][x] or not mask[y][x + 2]:
                color = 3
            elif not mask[y - 2][x] or not mask[y][x - 2]:
                color = 2
            else:
                color = 5 if (x + y // 2) % 13 > 3 else 15
            pixels[y][x] = color
    return pixels


def button(pixels, code):
    """Add an A or B badge without taking another OBJ palette."""
    for y in range(24):
        for x in range(20, 40):
            r = (x - 30)**2 + (y - 11)**2
            if r <= 81:
                fill = (13, 14) if code == 'A' else (6, 7)
                pixels[y][x] = 9 if r > 66 else 7 if r > 53 else fill[int(y >= 9)]
    for y, row in enumerate(FONT[code], 8):
        for x in range(7):
            if row & (64 >> x):
                pixels[y][27 + x] = 15 if code == 'A' else 9
    return pixels


def sword(badge=True):
    """A silver blade with jeweled guard, next to the red SNES A button."""
    pixels = [[0] * 40 for _ in range(24)]
    for y in range(24):
        for x in range(24):
            if 3 <= y <= 20 and 3 <= x <= 20:
                s, d = x + y - 23, x - y
                if -6 <= d and -3 <= s <= 3:
                    pixels[y][x] = (12, 15, 15, 5, 10, 11, 12)[s + 3]
                if -18 <= d <= -8 and -1 <= s <= 2:
                    pixels[y][x] = (9, 13, 14, 9)[s + 1]
                if abs(s) <= 7 and -10 <= d <= -7:
                    pixels[y][x] = (9, 7, 6, 5)[d + 10]
                if abs(d + 8) + abs(s) <= 4:
                    pixels[y][x] = 13 if abs(d + 8) + abs(s) < 4 else 7
                if (x-5)**2 + (y-18)**2 <= 5:
                    pixels[y][x] = 6 if y <= 18 else 7

    return button(pixels, 'A') if badge else [row[:24] for row in pixels]


def action(rows, badge):
    """Cliff Hanger uses a gloved fist for Hands and a boot for Feet."""
    # Each glyph occupies 20x20 pixels in the left half of the cue.
    assert len(rows) == 20 and all(len(row) == 20 for row in rows)
    pixels = [[0] * 40 for _ in range(24)]
    for y, row in enumerate(shape(rows), 2):
        pixels[y][:20] = row
    return button(pixels, badge)


def fist():
    return action((
        '00000000000000000000',
        '0000000ccc0cc0000000',
        '0000cccfffcaaccc0000',
        '000cffcfffcaafafc000',
        '000cffcffacfaafac000',
        '00cffacfaacaaabac000',
        '00cfaacaaacaabbac000',
        '00caabcaaacabbcbc000',
        '00cabbcbbbcbbbcac000',
        '00cbbc0ccccccccfc000',
        '000cccaafffffffac000',
        '000cafafaaaaaaabc000',
        '000caaacbbbbbbbc0000',
        '0000caaacccbbbbc0000',
        '00000caabbbbbbc00000',
        '00000966666666900000',
        '000009dddeeeed900000',
        '000009dee66eee900000',
        '00000999999999900000',
        '00000000000000000000',
    ), 'A')


def boot():
    return action((
        '00000000000000000000',
        '00caaaaaaaaac0000000',
        '00cffffaaaabc0000000',
        '00caaabbbbbbc0000000',
        '000c6666777900000000',
        '000cafabbbc000000000',
        '000caabbbbc000000000',
        '000cfaabbcc000000000',
        '000caabbcbbc00000000',
        '000cabbbbaac00000000',
        '000c6dd6baabc0000000',
        '00ca6ee6bbaabc000000',
        '00cabbbaaabbbaccc000',
        '00cbbbbaaaabbfffac00',
        '00cbbbbccbbbaaaabbc0',
        '00ccccccccccccccccc0',
        '00977799977777777790',
        '00999900999999999900',
        '00000000000000000000',
        '00000000000000000000',
    ), 'B')


def pair(other):
    # Trim the transparent margins to fit two symbols into five objects
    # across. The two-column meter still fits beside them at full size.
    up = arrow(0)
    return [a[2:22] + b[2:22] for a, b in zip(up, other)]


def bitplanes(tile):
    return bytes(sum(((ink >> bit) & 1) << (7-x) for x, ink in enumerate(row))
                 for pair in (0, 2) for row in tile for bit in (pair, pair+1))


class Atlas:
    def __init__(self):
        self.tiles = []
        self.ids = {}

    def tile(self, pixels):
        data = bitplanes(pixels)
        if data not in self.tiles:
            self.tiles.append(data)
        return self.tiles.index(data)

    def layout(self, name, offset):
        self.ids[name] = offset

    def sprite(self, x, y, tile, ink=GOLD, mirror=False):
        self.objects.extend([x, y, tile, 0x30 | (ink << 1) | (0x40 if mirror else 0)])

    def text(self, x, y, word, ink=GOLD):
        for ch in word:
            if ch != ' ':
                self.sprite(x, y, self.alphabet[ch], ink)
            x += 8

    def banner(self, y, word, ink=GOLD):
        left = 128 - len(word) * 4
        self.text(left, y, word, ink)
        self.sprite(left - 15, y, self.wing, ink)
        self.sprite(256 - left + 7, y, self.wing, ink, True)

    def icon(self, pixels):
        left = 128 - len(pixels[0]) // 2
        for y in range(0, len(pixels), 8):
            for x in range(0, len(pixels[0]), 8):
                tile = [row[x:x+8] for row in pixels[y:y+8]]
                if any(any(row) for row in tile):
                    self.sprite(left+x, 2+y, self.tile(tile))

    def new(self, name):
        self.objects = bytearray()
        self.layout(name, len(self.oam))
        self.text(14, 6, 'ROOM')
        self.layout('ROOM', len(self.objects))
        self.text(50, 6, '00', IVORY)
        self.text(198, 6, 'SCORE')
        self.layout('SCORE', len(self.objects))
        self.text(190, 18, '0000000', IVORY)
        self.layout('LIVES', len(self.objects))
        for i in range(6):
            self.sprite(14 + i*9, 18, self.heart, RUBY)

    def save(self):
        count = len(self.objects) // 4
        for line in range(26):
            assert sum(y <= line < y+8 for y in self.objects[1::4]) <= 32
        assert all(y+8 <= 26 for y in self.objects[1::4])
        assert 4 * count <= SIZE
        self.oam.extend(self.objects + HIDDEN * (SIZE // 4 - count))

    def generate(self):
        self.oam = bytearray()
        self.alphabet = {ch: self.tile(letter(rows)) for ch, rows in FONT.items()}
        self.heart = self.tile(shape(('01100110', '21211222', '21222222', '22222223',
                                      '02222230', '00222300', '00033000', '00000000')))
        self.wing = self.tile(shape(('00000000', '10000000', '21111111', '03222222',
                                     '00033333', '00000122', '00000003', '00000000')))
        self.tick = self.tile(shape(('01100000', '12200000', '12200000', '12200000',
                                     '12200000', '12300000', '33300000', '44400000')))
        self.layout('SIZE', SIZE)
        self.layout('ZERO', self.alphabet['0'])
        self.new('IDLE')
        self.save()
        for message, ink in [('GOOD', JADE), ('MISS', RUBY), ('PAUSED', GOLD)]:
            self.new(message)
            self.banner(11, message, ink)
            self.save()
        for name, pixels in (('UP', arrow(0)), ('DOWN', arrow(2)),
                             ('LEFT', arrow(3)), ('RIGHT', arrow(1)),
                             ('SWORD', sword()), ('HANDS', fist()), ('FEET', boot()),
                             ('UP_LEFT', pair(arrow(3))), ('UP_RIGHT', pair(arrow(1))),
                             ('UP_SWORD', pair(sword(False)))):
            self.new(name)
            self.layout('METER', len(self.objects))
            # End each tick at Y=17 to keep the line with seven score
            # digits and six hearts within the SNES 32-object limit.
            for i in range(8):
                self.sprite(99 - i*4, 10, self.tick, SKY)
                self.sprite(149 + i*4, 10, self.tick, SKY, True)
            self.icon(pixels)
            self.save()

    def write(self, folder):
        directory = Path(folder)
        directory.mkdir(parents=True, exist_ok=True)
        self.generate()
        assert len(self.tiles) <= 256
        (directory / 'tiles.bin').write_bytes(b''.join(self.tiles))
        (directory / 'palette.bin').write_bytes(palettes())
        (directory / 'oam.bin').write_bytes(self.oam)
        (directory / 'layout.inc').write_text(''.join(
            f'.def CPUI.{name} {value}\n' for name, value in self.ids.items()), encoding='ascii')


if __name__ == '__main__':
    Atlas().write(sys.argv[1])

"""Exercise real linked MSU-1 methods on a 65C816 CPU with simulated I/O.

Run after a ROM build with matching WLA .sym and py65 + tmr4/py65816
on PYTHONPATH. Usage: python tools/check_msu_runtime.py [path/to/game.sfc]
This checks code paths and queued DMA descriptors, not PPU/SD timing.
"""
from pathlib import Path
import struct
import sys

from py65816.devices.mpu65c816 import MPU


ROM_PATH = Path(sys.argv[1] if len(sys.argv) > 1 else 'build/SuperDragonsLairArcade.sfc')
ROM = ROM_PATH.read_bytes()
SYMS = {}
# Local symbols are repeated in other object files. Scope to each MSU class.
scope = ''
for line in ROM_PATH.with_suffix('.sym').read_text().splitlines():
    if line.startswith(';') or not line.strip():
        continue
    addr, name = line.split()[:2]
    if name in ('Msu1.init.MTD', 'Msu1.audio.init.MTD'):
        scope = name.split('.init.')[0]
    if scope and name == scope + '.CLS':
        scope = ''
    if not name.startswith('_') or scope:
        SYMS[(scope if name.startswith('_') else '') + name] = int(addr.split(':')[1], 16)

# Direct page for the object. Offsets include the 28-byte iteratorStruct.
DP = 0x400
COUNT, CHAPTERS, FRAME, CHAPTER, TABLE = [DP+i for i in (0x26, 0x28, 0x2a, 0x30, 0x32)]
PLAYING, FB1, FB2, FRAME_WAIT, VIDEO_MODE = [DP+i for i in (0x3b, 0x46, 0x50, 0x68, 0x71)]
NEXT_CHAPTER, SKIP_FRAME, SKIP_LIMIT = DP+0x38, DP+0x72, DP+0x74
CLOCK, SCREEN, QUEUE = [SYMS[k] for k in ('GLOBAL.currentFrame','MainScreen','GLOBAL.dmaQueue.1')]
PENDING = SYMS['GLOBAL.msuDmaPending']
SLOT = SYMS['GLOBAL.currentDmaQueueSlot']
BASE, FIRST = 0xfffc, 0x12000  # table crosses a bank boundary


def header(frame, entries=640, tiles=512, colors=128):
    return struct.pack('<HI', frame, entries | (tiles << 11) | (colors << 22))


class Bus:
    def __init__(self, n=2):
        self.ram = bytearray(1 << 24)
        self.ram[0xc00000:0xc00000+len(ROM)] = ROM
        self.ram[0x8000:0x10000] = ROM[0x8000:0x10000]
        self.ram[PLAYING] = 1
        self.ram[SYMS['GLOBAL.dmaQueueChannel.flag']] = 1
        self.ram[0xc00000 + SYMS['core.input.refresh']] = 0x60 # no controllers
        self.uploads = []
        struct.pack_into('<HH', self.ram, COUNT, n, 516)
        struct.pack_into('<HI', self.ram, CHAPTER, 300, BASE)
        struct.pack_into('<HHH', self.ram, FB1, 0x2000, 0, 0)
        struct.pack_into('<HHH', self.ram, FB2, 0x6000, 0x800, 0)
        self.data = bytearray(FIRST)
        struct.pack_into('<I', self.data, 32 + 4*300, BASE)
        struct.pack_into('<BHB', self.data, BASE, 300 & 255, n, 0)
        self.data[:31] = b'S-MSU1' + ROM[0xffc0:0xffd5] + struct.pack('<BBH', 5, 24, 516)
        for i in range(n):
            struct.pack_into('<I', self.data, BASE + 4 + i*4, len(self.data))
            self.data += header(i) + bytes(1280 + 16384 + 256)
        self.pos, self.seeks, self.reads = FIRST, [], 0
        self.delay, self.busy, self.audio, self.polls = 0, 0, 0, 0
        # _startNextVideo calls makePhysical on both backgrounds. The test
        # starts from initialized framebuffers, so stub only object dispatch.
        self.ram[0xc00000 + SYMS['core.object.call']] = 0x60  # RTS
        self.cpu = MPU(memory=self)
        self.cpu.mode = 0
        self.cpu.pbr, self.cpu.dbr, self.cpu.dpr = 0xc0, 0x7e, DP

    def __getitem__(self, a):
        if a == 0x2000:
            self.polls += 1
            if self.busy:
                self.busy -= 1
                return 0x80
            return self.audio
        if a == 0x2001:
            assert not self.busy
            self.pos += 1
            self.reads += 1
            return self.data[self.pos - 1]
        return self.ram[a]

    def __setitem__(self, a, v):
        self.ram[a] = v
        if a == 0x420b and v == 1:  # MDMAEN, channel 0
            source, bank, length = struct.unpack_from('<HBH', self.ram, 0x4302)
            if source == 0x2001 and bank == 0:
                dest = self.ram[0x4301]
                assert dest in (0x18, 0x22) and self.ram[0x4300] & 8
                self.uploads.append((dest, length))
                self.pos += length
        if a == 0x2003:
            self.pos = struct.unpack_from('<I', self.ram, 0x2000)[0]
            self.seeks.append(self.pos)
            self.busy = self.delay

    def call(self, label, a=0, scope='Msu1', error=None):
        c = self.cpu
        c.pc, c.sp, c.p, c.a = SYMS[scope + label], 0x1eff, 0, a
        if label == 'core.nmi.play':
            c.stPush(c.pbr)
            c.stPushWord(0xffff)
            c.stPush(c.p)
        else:
            c.stPushWord(0xfffe)
        for _ in range(700000):
            if c.pc == 0xffff:
                assert error is None and c.sp == 0x1eff
                return bool(c.p & 1)
            if c.pc == SYMS['core.error.trigger']:
                code = c.WordAt(c.sp+3)
                assert error and code == SYMS[error], (label, code)
                return
            c.step()
        raise AssertionError(f'{label} did not return: {c!r}')

    def tick(self, free=16):
        # Fill the queue with unrelated transfers to exercise each failure.
        for slot in range(16 - free):
            p = QUEUE + (self[SLOT] + 8*slot) % 128
            struct.pack_into('<HHBHB', self.ram, p, 2, 0, 0x40, 0x1234, 0x7e)
        self.call('_play')
        transfers = []
        for slot in range(16):
            p = QUEUE + (self[SLOT] + 8*slot) % 128
            length, target, flags, source, bank = struct.unpack_from('<HHBHB', self.ram, p)
            if flags & 0x80:
                assert source == 0x2001 and bank == 0
                transfers.append((length, target, flags))
        self.process_dma()
        return transfers

    def process_dma(self):
        self.call('core.dma.processQueue', scope='')
        assert not self[PENDING]
        self.call('core.nmi.play', scope='')
        assert self[0x212c] == self[SCREEN]


def check_inputs():
    b = Bus()
    # Undo the refresh stub used by the DMA-only tests.
    refresh = SYMS['core.input.refresh']
    b.ram[0xc00000 + refresh] = ROM[refresh]
    trigger, pending = SYMS['inputDevice.trigger'], SYMS['GLOBAL.pendingTrigger']
    struct.pack_into('<H', b.ram, trigger, 0x100)  # current tick sees RIGHT
    for mask in (0x0400, 0x0400, 0):  # DOWN pressed, held, then released
        struct.pack_into('<H', b.ram, 0x4218, mask)
        b.call('core.input.refresh', scope='')
        assert b.cpu.WordAt(trigger) == 0x0100
        assert b.cpu.WordAt(pending) == 0x0400
    print('PASS controller press survives multiple refreshes during an object tick')


def check_video():
    first = [(1280, 0x800, 0xd0), (8192, 0x6000, 0xd0)]
    second = [(8192, 0x8000, 0xd0), (256, 0, 0xd2)]
    b = Bus()
    b.ram[FRAME_WAIT] = 73
    assert b.tick() == first and b.tick() == second and b[SCREEN] == 2
    assert b[FRAME_WAIT] == 73
    assert b.tick() == [(1280, 0, 0xd0), (8192, 0x2000, 0xd0)]
    assert b.tick() == [(8192, 0x4000, 0xd0), (256, 0, 0xd2)] and b[SCREEN] == 1
    for _ in range(21):
        assert not b.tick()
    assert b[CLOCK] == 10 and b[FRAME] == 1 and b.reads == 12 and not b.seeks
    b = Bus()
    b.ram[VIDEO_MODE] = 1
    for _ in range(25):
        b.tick()
    assert b[CLOCK] == 12 and b.reads == 12 and not b.seeks
    for failure in range(4):
        b = Bus()
        assert b.tick(failure if failure < 2 else 16) == first[:failure]
        assert b.tick(max(0, failure-2)) == second[:max(0, failure-2)]
        assert b[SCREEN] == 0 and b[CLOCK] == 1
        assert b.tick() == first and b.tick() == second and b[SCREEN] == 2
        assert len(b.seeks) == 2 and b.pos == len(b.data)
    b = Bus()
    assert b.tick() == first
    b.call('_pause')
    b.call('_resume')
    assert b.tick() == first and b.tick() == second and b.seeks == [BASE+4, FIRST]
    print('PASS NTSC/PAL cadence, final frame hold, four DMA rejections, pause/resume')


def check_dma_timing():
    for half in (1, 2):
        b = Bus()
        b.ram[SCREEN] = 0x11  # BG1 + sprites
        if half == 2:
            b.tick()
        b.call('_play')
        assert b[PENDING] and b[SCREEN] == 0x11
        # Missing an IRQ must not queue both halves or read another header.
        queue = bytes(b.ram[QUEUE:QUEUE+128])
        b.call('_play')
        assert b.reads == 6 and b.ram[QUEUE:QUEUE+128] == queue
        b.process_dma()
        if half == 1:
            assert b[SCREEN] == 0x11
            b.tick()
        assert b[SCREEN] == 0x12
        assert b.uploads == [(0x18, 1280), (0x18, 8192), (0x18, 8192), (0x22, 256)]

        for reset in ('core.dma.flushQueue', 'core.dma.resetHardware'):
            b = Bus()
            b.ram[SCREEN] = 0x11
            if half == 2:
                b.tick()
            b.call('_play')
            b.call(reset, scope='')
            assert not b[PENDING]
            b.call('_playVideo', 300)
            b.process_dma()
            assert b[SCREEN] == 0x11 and not any(port == 0x22 for port, _ in b.uploads)

    # An ordinary palette write must not toggle video layers.
    b = Bus()
    struct.pack_into('<HHBHB', b.ram, QUEUE, 32, 0, 0xc2, 0x1234, 0x7e)
    b.process_dma()
    assert b[SCREEN] == 0
    b.call('_playVideo', 300)
    b.call('_pause')
    for _ in range(3):
        assert not b.tick()
    assert not b[PLAYING] and not b.seeks
    b.call('_resume')
    assert not b.tick() and b.tick()
    b.ram[CLOCK+1] = 3
    b.call('_stop')
    assert b.cpu.WordAt(CLOCK) == 0
    print('PASS deferred IRQ, NMI presentation, DMA cancellation, scheduled pause and full clock reset')


def check_chapter():
    for skip in (0, 1, 2):
        b = Bus()
        struct.pack_into('<H', b.ram, NEXT_CHAPTER, 300)
        b.ram[SKIP_FRAME] = skip
        b.call('_startNextVideo')
        target = 1 if skip == 1 else 0
        frame_addr = FIRST + target*(6+1280+16384+256)
        seeks = [32 + 4*300, BASE] + ([BASE+8] if target else []) + [frame_addr]
        assert b.seeks == seeks and b.pos == frame_addr
        assert b[0x2004] == (300 & 255) and b[0x2005] == 1
        assert b[0x2007] == 1 and b[0x2006] == 255
        assert b[CLOCK] == target and len(b.tick()) == 2 and b.seeks == seeks
    # Limits are encoded as start + 1, with zero reserved for cutscenes.
    for limit, expected in ((0, 3), (1, 0), (2, 1), (3, 2), (4, 3)):
        b = Bus(n=4)
        struct.pack_into('<H', b.ram, NEXT_CHAPTER, 300)
        b.ram[SKIP_FRAME], b.ram[SKIP_LIMIT] = 3, limit
        b.call('_startNextVideo')
        assert b.cpu.WordAt(CLOCK) == expected
    for n in (0, 65536):
        b = Bus()
        struct.pack_into('<H', b.ram, NEXT_CHAPTER, 300)
        b.data[BASE+1:BASE+4] = n.to_bytes(3, 'little')
        b.call('_startNextVideo', error='E_Msu1InvalidChapter')
        assert b.seeks == [32 + 4*300, BASE]*2
    print('PASS chapter zero-offset seek, skip, bad counts, and audio/data independence')


def check_faults():
    b = Bus()
    b.delay = 10000  # longer than the old $2000 poll budget
    assert b.call('_isMsu1FilePresent') and b.seeks == [0]
    assert b.cpu.WordAt(CHAPTERS) == 516
    b.call('_msu1SeekToFrame', 65535)
    assert b.seeks[-2:] == [BASE+8, FIRST+6+1280+16384+256]
    b = Bus()
    b.pos = 0
    assert len(b.tick()) == 2 and b.seeks == [BASE+4, FIRST]
    for bad in (header(1), header(0, tiles=513), header(0, entries=639),
                header(0, colors=144), header(0, colors=0), header(0, tiles=0)):
        b = Bus()
        b.data[FIRST:FIRST+6] = bad
        b.call('_uploadFirstChunk', error='E_Msu1FrameBad')
        assert b.seeks == [BASE+4, FIRST]*8 and not b[QUEUE+4]
    b = Bus()
    b.delay = 70000
    b.call('_isMsu1FilePresent', error='E_Msu1SeekTimeout')
    print('PASS slow/stalled seeks, contiguous file header, clamped pointer, transient and persistent frame faults')


def check_audio():
    for scope in ('Msu1', 'Msu1.audio'):
        for status in (0, 8, 64):
            b = Bus()
            b.audio = status
            b.call('_playAudio', 900, scope)
            assert b[0x2006] == (0 if status else 255)
            if status == 64:
                assert b.polls == 65535
            b.call('_resume', scope=scope)
            assert b[0x2006] == (0 if status else 255)
    print('PASS audio start, missing track and permanent AUDIO_BUSY in both classes')


if __name__ == '__main__':
    check_inputs()
    check_video()
    check_dma_timing()
    check_chapter()
    check_faults()
    check_audio()

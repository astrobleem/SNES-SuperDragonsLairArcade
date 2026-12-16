"""Check the direction records consumed by the ROM, without video or a ROM build."""

import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import NamedTuple
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import xmlsceneparser

EVENTS = TOOLS.parent / "data" / "events"
MASK = {
    "left": "JOY_DIR_LEFT", "right": "JOY_DIR_RIGHT",
    "up": "JOY_DIR_UP", "down": "JOY_DIR_DOWN",
    "action": "JOY_BUTTON_A", "start": "0",
}
HIDE = 0x02


class Window(NamedTuple):
    start: int
    end: int
    mask: str
    result: str
    target: str


def frame(node):
    # Convert absolute timestamps at 23.9777 fps before subtracting the origin.
    seconds = int(node.attrib["min"]) * 60 + int(node.attrib["second"])
    return (seconds * 1000 + int(node.attrib["ms"])) * 239777 // 10_000_000


def xml_windows(chapter):
    origin = frame(chapter.find("timeline/timestart"))
    for event in chapter.findall("events/event[@type='direction']"):
        direction = event.find("params/str[@key='type']").attrib["value"]
        result = event.find("result/*")
        yield Window(max(0, frame(event.find("timeline/timestart")) - origin),
                     max(0, frame(event.find("timeline/timeend")) - origin),
                     MASK[direction], result.tag, result.get("name", "none"))


def compile_chapter(path, number, folder):
    options = dict(infile=str(path), chapterfolder=folder, chapterlabel=path.stem,
                   chapternumber=number, fps=23.9777)
    xmlsceneparser.writeEventFile(xmlsceneparser.parseEvents(options), options)
    for line in Path(folder, "chapter.data").read_text().splitlines():
        if "Event.direction_generic.CLS.PTR" in line:
            _, start, end, result, target, mask, flags = map(str.strip, line.split(","))
            yield Window(int(start[1:], 16), int(end[1:], 16), mask,
                         result.split(".")[1], target), int(flags)


class DirectionPromptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.expected = {}
        cls.records = {}
        cls.deaths = set()
        cls.skip_limits = {}
        # The parser warns about the length of every direction_generic symbol.
        with tempfile.TemporaryDirectory() as folder, patch.object(xmlsceneparser.logging, "warning"):
            for number, path in enumerate(sorted(EVENTS.glob("*.xml"))):
                chapter = ET.parse(path).getroot()
                if (chapter.find("params/int[@key='kills_player'][@value='1']") is not None
                        or chapter.find("result/lastcheckpoint") is not None
                        or chapter.find("result/restartchapter") is not None):
                    cls.deaths.add(path.stem)
                cls.expected[path.stem] = list(xml_windows(chapter))
                cls.records[path.stem] = list(compile_chapter(path, number, folder))
                table = Path(folder, "chapter.data").read_text().splitlines()
                chapter_record = next(row for row in table if "Event.chapter.CLS.PTR" in row)
                cls.skip_limits[path.stem] = int(chapter_record.split(",")[-1])

    def test_late_input_cannot_skip_the_next_prompt(self):
        for name in self.records:
            visible = self.visible(name)
            with self.subTest(chapter=name):
                limit = visible[0][0] + 1 if visible and not name.startswith("atmd_") else 0
                self.assertEqual(self.skip_limits[name], limit)
        self.assertEqual(self.skip_limits["ccr_seq3"], 12)
        self.assertEqual(self.skip_limits["vest_stagger"], 1)

    def test_inputs_keep_xml_order_timing_masks_and_results(self):
        for name, records in self.records.items():
            with self.subTest(chapter=name):
                self.assertEqual([w for w, _ in records], self.expected[name])
                for _, flags in records:
                    self.assertIn(flags, (0, HIDE))

    def test_only_safe_inputs_are_shown_and_every_safe_frame_has_a_prompt(self):
        for name, windows in self.expected.items():
            if name.startswith("atmd_"):
                continue
            # The first active event matching a button handles the press.
            # In gg_climbs_stairs a second UP event leads to a death.
            active = {}
            for window in windows:
                for frame_id in range(window.start, window.end):
                    active.setdefault((frame_id, window.mask), window)

            safe = {(f, mask): w for (f, mask), w in active.items()
                    if w.target not in self.deaths and w.result in ("playchapter", "none")}
            # An alternative may cover a hidden input only for the same
            # destination, and only while its own [start, end) window is open.
            expected = {(f, w.target) for (f, _), w in safe.items()}
            shown = set()
            for w, flags in self.records[name]:
                if flags & HIDE:
                    continue
                with self.subTest(chapter=name, window=w):
                    for f in range(w.start, w.end):
                        self.assertEqual(safe.get((f, w.mask)), w, f"frame {f}")
                        shown.add((f, w.target))
            with self.subTest(chapter=name):
                self.assertEqual(expected, shown)

    def visible(self, name):
        return sorted((w.start, w.end, w.mask) for w, flags in self.records[name]
                      if not flags & HIDE)

    def test_fire_room_and_reversed_shaft_hide_chained_deaths(self):
        self.assertEqual(self.visible("firm_seq3"), [(27, 50, "JOY_DIR_UP")])
        self.assertEqual(self.visible("fplr_seq3"), [
            (0, 8, "JOY_DIR_LEFT"), (16, 24, "JOY_DIR_LEFT"), (33, 40, "JOY_DIR_LEFT")])

    def test_river_keeps_both_sides_of_partial_overlaps(self):
        self.assertEqual(self.visible("ugr_second_rapids"), [
            (26, 45, "JOY_DIR_LEFT"), (44, 59, "JOY_DIR_UP")])
        self.assertEqual(self.visible("ugr_third_rapids"), [
            (24, 44, "JOY_DIR_RIGHT"), (43, 59, "JOY_DIR_UP")])

    def test_stairs_show_up_before_the_action_window(self):
        self.assertEqual(self.visible("gg_climbs_stairs"), [
            (0, 51, "JOY_DIR_UP"), (36, 51, "JOY_BUTTON_A")])


if __name__ == "__main__":
    unittest.main()

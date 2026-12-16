"""Editor prompt regressions. No Tk display or laserdisc media needed."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

if __package__:
    from . import gui
else:
    import gui


class EditorPrompts(unittest.TestCase):
    def editor(self, chapter):
        app = gui.MSUGeneratorGUI.__new__(gui.MSUGeneratorGUI)
        app._chapter_events, app._chapter_meta = gui._parse_chapter_events(chapter)
        app.root = Mock()
        app.src_canvas = Mock()
        app.src_canvas.winfo_width.return_value = 256
        app.src_canvas.winfo_height.return_value = 160
        app._update_evt_dirty_label = Mock()
        app._redraw_event_canvas = Mock()
        app._log = Mock()
        return app

    def assert_arrows(self, app, *directions):
        calls = app.src_canvas.create_polygon.call_args_list
        self.assertCountEqual([c.kwargs["fill"] for c in calls],
                              [gui.DIR_COLORS[d] for d in directions])
        app.src_canvas.create_polygon.reset_mock()

    def test_elevator_and_fire_traps(self):
        self.assertEqual(gui.SCENE_PREFIXES["falling_platform_long_reversed"], "fplr_")
        app = self.editor("fplr_seq3")
        for frame in range(43):
            app._draw_event_overlay(frame)
            if 0 <= frame < 8 or 16 <= frame < 24 or 33 <= frame < 40:
                self.assert_arrows(app, "left")
            else:
                self.assert_arrows(app)

        app = self.editor("firm_seq3")
        app._draw_event_overlay(0)  # direction-1 goes to a chained death
        self.assert_arrows(app)
        app._draw_event_overlay(27)
        self.assert_arrows(app, "up")

    def test_clip_shows_both_edges_and_the_overlap(self):
        app = self.editor("ugr_second_rapids")
        app._clip_frames = [(None, None)] * 3
        app._clip_playing = True
        app._clip_frame_idx = 0
        app.scrub_var = Mock()
        app.scrub_var.get.return_value = 43
        app.snes_canvas = Mock()
        app._display_on_canvas = Mock()
        for arrows in [("left",), ("up", "left"), ("up",)]:
            app._clip_tick()
            self.assert_arrows(app, *arrows)

    def test_edits_recompute_other_prompts_and_survive_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            for path in gui.EVENTS_DIR.glob("firm_*.xml"):
                shutil.copy(path, tmp)
            with patch.object(gui, "EVENTS_DIR", Path(tmp)):
                # Saving a multi-step death chapter must preserve kills_player.
                self.editor("firm_seq7")._save_events_xml()
                app = self.editor("firm_seq4")
                app._draw_event_overlay(20)
                self.assert_arrows(app, "left")
                # The first safe path used to cover a duplicate down prompt.
                with patch.object(gui.simpledialog, "askstring", return_value="firm_seq7"):
                    app._edit_event_target(0)
                self.assert_arrows(app, "down")
                app._chapter_events[2].start_frame = 21
                app._mark_events_dirty()
                self.assert_arrows(app)
                app._save_events_xml()
                saved = self.editor("firm_seq4")
                saved._draw_event_overlay(20)
                self.assert_arrows(saved)
                saved._draw_event_overlay(21)
                self.assert_arrows(saved, "down")

    def test_score_only_action_and_attract_mode(self):
        app = self.editor("intr_castle_exterior")
        app._draw_event_overlay(230)
        self.assert_arrows(app, "action")
        app = self.editor("atmd_attract_movie")
        app._draw_event_overlay(0)
        self.assert_arrows(app)


if __name__ == "__main__":
    unittest.main()

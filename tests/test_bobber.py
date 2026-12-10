from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw

import fish
from bobber_vision import BobberMatcher, Gear


def run_loop(confirmed):
    bot = fish.Fisher(dict(fish.DEFAULTS))
    bot.game_pid = 123
    audio = Mock()
    frame = np.ones((16, 16, 3), dtype=np.uint8)
    result = iter(confirmed)
    cast_keys = []
    heard = []

    def press(*_):
        cast_keys.append("F")
        return True

    def wait_for_bite(*_):
        heard.append("bite wait")
        bot.stop()
        return False, False

    with patch.object(bot, "_wait_for_game", return_value=True), patch.object(bot, "_bobber_frame", return_value=frame):
        with patch.object(bot, "_press_if_active", press), patch.object(bot, "_tick", return_value=True):
            with patch.object(bot, "_confirm_bobber", side_effect=lambda *a: next(result)):
                with patch.object(bot, "_listen_for_bite", wait_for_bite):
                    bot._loop(audio, Mock(), "f", Mock(), .66, Mock())
    return bot, cast_keys, heard, audio


class BobberTests(unittest.TestCase):
    def test_new_template_hit_ignores_static_gear(self):
        with tempfile.TemporaryDirectory(dir=".") as scratch:
            file = Path(scratch) / "test-gear.png"
            # An original drawing for tests, not a game asset.
            template = Image.new("RGBA", (29, 29))
            brush = ImageDraw.Draw(template)
            brush.rectangle((6, 6, 22, 22), fill=(218, 154, 82, 255))
            brush.rectangle((9, 9, 19, 19), fill=(165, 104, 35, 255))
            brush.rectangle((4, 12, 24, 16), fill=(228, 172, 100, 255))
            brush.rectangle((12, 4, 16, 24), fill=(203, 140, 62, 255))
            template.save(file)
            background = Image.new("RGB", (95, 95), (25, 55, 74))
            frame = background.copy()
            frame.paste(template, (40, 30), template.getchannel("A"))
            matcher = BobberMatcher((file,))
            hit = matcher.find(np.asarray(frame), np.asarray(background))
            self.assertIsNotNone(hit)
            self.assertLessEqual(abs(hit.x - 54) + abs(hit.y - 44), 4)
            self.assertIsNone(matcher.find(np.asarray(frame), np.asarray(frame)))
            self.assertIsNone(matcher.find(np.asarray(background)))

    def test_invalid_cast_retries_before_listening_for_bite(self):
        bot, presses, heard, audio = run_loop([False, True])
        self.assertEqual(presses, ["F", "F"])
        self.assertEqual(heard, ["bite wait"])
        self.assertEqual((bot.casts, bot.misses), (2, 0))
        audio.open.assert_called_once_with()

    def test_audio_continues_across_bobber_confirmation(self):
        bot = fish.Fisher(dict(fish.DEFAULTS, settle=0))
        bot.game_pid = 123
        frame = np.ones((16, 16, 3), dtype=np.uint8)
        audio = Mock()
        audio.read_samples.side_effect = [np.full(2205, .01), np.full(2205, .02)]
        matcher = Mock()
        matcher.feed.side_effect = [.52, .87]
        presses = []

        def confirm(_, before, read_audio):
            read_audio()
            return True

        def press(*_):
            presses.append("F")
            if len(presses) == 2:
                bot.stop()
            return True

        with patch.object(bot, "_wait_for_game", return_value=True), patch.object(bot, "_bobber_frame", return_value=frame):
            with patch.object(bot, "_confirm_bobber", confirm), patch.object(bot, "_press_if_active", press):
                with patch.object(bot, "_tick", return_value=True):
                    bot._loop(audio, Mock(), "f", matcher, .66, Mock())

        self.assertEqual(presses, ["F", "F"])
        self.assertEqual((bot.bites, bot.best_match), (1, .87))
        matcher.reset.assert_called_once_with()
        np.testing.assert_array_equal(matcher.feed.call_args_list[0].args[0], np.full(2205, .01))
        np.testing.assert_array_equal(matcher.feed.call_args_list[1].args[0], np.full(2205, .02))
        audio.discard_pending.assert_not_called()

    def test_recent_match_during_confirmation_can_reel_after_confirming(self):
        bot = fish.Fisher(dict(fish.DEFAULTS, settle=0))
        bot.game_pid = 123
        frame = np.ones((16, 16, 3), dtype=np.uint8)
        audio = Mock()
        audio.read_samples.return_value = np.full(2205, .02)
        matcher = Mock()
        matcher.feed.return_value = .88
        presses = []

        def confirm(_, before, read_audio):
            self.assertEqual(len(presses), 1)
            read_audio()
            self.assertEqual(len(presses), 1)
            return True

        def press(*_):
            presses.append("F")
            if len(presses) == 2:
                bot.stop()
            return True

        with patch.object(bot, "_wait_for_game", return_value=True), patch.object(bot, "_bobber_frame", return_value=frame):
            with patch.object(bot, "_confirm_bobber", confirm), patch.object(bot, "_press_if_active", press):
                with patch.object(bot, "_tick", return_value=True):
                    bot._loop(audio, Mock(), "f", matcher, .66, Mock())

        self.assertEqual(presses, ["F", "F"])
        self.assertEqual(bot.bites, 1)
        audio.read_samples.assert_called_once_with()

    def test_no_bobber_stops_after_three_unconfirmed_casts(self):
        with self.assertRaisesRegex(RuntimeError, "No gold bobber gear after 3 attempts"):
            run_loop([False, False, False])

    def test_confirmation_requires_two_frames_and_times_out_in_four_seconds(self):
        bot = fish.Fisher(dict(fish.DEFAULTS))
        blank = np.zeros((8, 8, 3), dtype=np.uint8)
        frame = np.ones_like(blank)
        matches = Mock()
        elapsed = [0.0]

        def advance(seconds):
            elapsed[0] += seconds

        with patch.object(bot, "_bobber_frame", return_value=frame):
            with patch.object(fish.time, "monotonic", side_effect=lambda: elapsed[0]):
                with patch.object(fish.time, "sleep", side_effect=advance):
                    matches.find.return_value = None
                    self.assertFalse(bot._confirm_bobber(matches, blank))
                    self.assertGreaterEqual(elapsed[0], 4)
                    self.assertLess(elapsed[0], 4.2)

                    gear = Gear(10, 10, 24, .93)
                    matches.find.side_effect = [gear, None, gear, gear]
                    elapsed[0] = 0.0
                    self.assertTrue(bot._confirm_bobber(matches, blank))
                    self.assertAlmostEqual(elapsed[0], .45)

    def test_focus_loss_does_not_count_as_failed_confirmation(self):
        bot = fish.Fisher(dict(fish.DEFAULTS))
        with patch.object(bot, "_bobber_frame", return_value=None):
            with patch.object(bot, "_wait_for_game", return_value=False):
                self.assertIsNone(bot._confirm_bobber(Mock(), np.empty((1, 1, 3))))


if __name__ == "__main__":
    unittest.main()

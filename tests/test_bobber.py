from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw

import soundcheck
from bobber_vision import BobberMatcher, Gear


def run_loop(confirmed):
    bot = soundcheck.Fisher(dict(soundcheck.DEFAULTS))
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
        bot = soundcheck.Fisher(dict(soundcheck.DEFAULTS, settle=0))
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
        bot = soundcheck.Fisher(dict(soundcheck.DEFAULTS, settle=0))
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
        bot = soundcheck.Fisher(dict(soundcheck.DEFAULTS))
        blank = np.zeros((8, 8, 3), dtype=np.uint8)
        frame = np.ones_like(blank)
        matches = Mock()
        elapsed = [0.0]

        def advance(seconds):
            elapsed[0] += seconds

        with patch.object(bot, "_bobber_frame", return_value=frame):
            with patch.object(soundcheck.time, "monotonic", side_effect=lambda: elapsed[0]):
                with patch.object(soundcheck.time, "sleep", side_effect=advance):
                    matches.find.return_value = None
                    self.assertFalse(bot._confirm_bobber(matches, blank))
                    self.assertGreaterEqual(elapsed[0], 4)
                    self.assertLess(elapsed[0], 4.2)

                    gear = Gear(10, 10, 24, .93)
                    matches.find.side_effect = [None, gear, None, gear, gear]
                    elapsed[0] = 0.0
                    self.assertTrue(bot._confirm_bobber(matches, blank))
                    self.assertAlmostEqual(elapsed[0], .30)

    def test_focus_loss_does_not_count_as_failed_confirmation(self):
        bot = soundcheck.Fisher(dict(soundcheck.DEFAULTS))
        with patch.object(bot, "_bobber_frame", return_value=None):
            with patch.object(bot, "_wait_for_game", return_value=False):
                self.assertIsNone(bot._confirm_bobber(Mock(), np.empty((1, 1, 3))))

    def test_waits_for_old_bobber_to_disappear_without_casting(self):
        bot = soundcheck.Fisher(dict(soundcheck.DEFAULTS))
        old = Gear(30, 30, 26, .9)
        bot.old_bobber = old
        matcher = Mock()
        # One missed frame must not count as disappearance.
        matcher.track.side_effect = [old, None, old, None, None]
        with patch.object(bot, "_bobber_frame", return_value=np.zeros((80, 80, 3))):
            with patch.object(soundcheck.time, "sleep"):
                self.assertTrue(bot._wait_for_old_bobber(matcher))
        self.assertIsNone(bot.old_bobber)
        self.assertEqual(matcher.track.call_count, 5)

    def test_old_gear_must_disappear_before_same_location_can_confirm(self):
        bot = soundcheck.Fisher(dict(soundcheck.DEFAULTS))
        gear = Gear(30, 30, 26, .9)
        old_frame = np.zeros((80, 80, 3), dtype=np.uint8)
        frames = [np.full_like(old_frame, i) for i in range(1, 6)]
        matcher = Mock()
        # Baseline has the old gear. Two absent frames release it.
        matcher.find.side_effect = [gear, None, None, None, gear, gear]
        matcher.track.side_effect = [gear, None, None]
        with patch.object(bot, "_bobber_frame", side_effect=frames):
            with patch.object(soundcheck.time, "sleep"):
                self.assertTrue(bot._confirm_bobber(matcher, old_frame))
        self.assertEqual(bot.last_bobber, gear)
        # Both new detections must use the empty third frame as their baseline.
        for call in matcher.find.call_args_list[-2:]:
            np.testing.assert_array_equal(call.args[1], frames[2])

    def test_static_old_bobber_never_confirms(self):
        bot = soundcheck.Fisher(dict(soundcheck.DEFAULTS))
        old = Gear(30, 30, 26, .9)
        matcher = Mock()
        matcher.find.side_effect = lambda frame, previous=None: old if previous is None else None
        matcher.track.return_value = old
        clock = [0.]
        with patch.object(bot, "_bobber_frame", return_value=np.ones((80, 80, 3))):
            with patch.object(soundcheck.time, "monotonic", side_effect=lambda: clock[0]):
                with patch.object(soundcheck.time, "sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)):
                    self.assertFalse(bot._confirm_bobber(matcher, np.ones((80, 80, 3))))
        self.assertIsNone(bot.last_bobber)

    def test_no_cast_is_sent_while_old_bobber_is_still_visible(self):
        bot = soundcheck.Fisher(dict(soundcheck.DEFAULTS, settle=0))
        bot.game_pid = 123
        bot.last_bobber = None
        gear = Gear(30, 30, 26, .9)
        audio = Mock()
        audio.read_samples.return_value = np.zeros(2205)
        detector = Mock()
        detector.feed.return_value = .95
        controller = Mock()
        clock = [0.]

        def confirmed(*_):
            bot.last_bobber = gear
            return True

        # No real keys or delays. The first key casts and the second reels.
        with patch.object(bot, "_wait_for_game", return_value=True), patch.object(bot, "_bobber_frame", return_value=np.ones((80,80,3))):
            with patch.object(bot, "_press_if_active", return_value=True) as press:
                with patch.object(bot, "_confirm_bobber", confirmed), patch.object(bot, "_tick", return_value=True):
                    with patch.object(soundcheck.time, "monotonic", side_effect=lambda: clock[0]):
                        with patch.object(soundcheck.time, "sleep", side_effect=lambda s: clock.__setitem__(0, clock[0] + s)):
                            visual = Mock()
                            visual.track.return_value = gear
                            with self.assertRaisesRegex(RuntimeError, "previous bobber is still visible"):
                                bot._loop(audio, controller, "f", detector, .66, visual)
                self.assertEqual(press.call_count, 2)

    def test_bright_water_without_gear_is_not_a_match(self):
        with tempfile.TemporaryDirectory(dir=".") as scratch:
            file = Path(scratch) / "gear.png"
            template = Image.new("RGBA", (29, 29))
            brush = ImageDraw.Draw(template)
            brush.ellipse((4, 4, 24, 24), fill=(214, 159, 75, 255))
            brush.ellipse((9, 9, 19, 19), fill=(56, 42, 30, 255))
            brush.rectangle((12, 1, 16, 5), fill=(239, 191, 102, 255))
            template.save(file)
            y, x = np.indices((180, 240))
            wave = 22 * np.sin(x / 30 + y / 22)
            water = np.stack((160 + wave, 125 + wave, 70 + wave), axis=-1).astype(np.uint8)
            self.assertIsNone(BobberMatcher((file,)).find(water))

    def test_dim_and_intermediate_scale_icons_on_waves(self):
        with tempfile.TemporaryDirectory(dir=".") as scratch:
            file = Path(scratch) / "gear.png"
            icon = Image.new("RGBA", (29, 29))
            brush = ImageDraw.Draw(icon)
            brush.ellipse((4, 4, 24, 24), fill=(214, 159, 75, 255))
            brush.ellipse((9, 9, 19, 19), fill=(56, 42, 30, 255))
            brush.rectangle((12, 1, 16, 5), fill=(239, 191, 102, 255))
            brush.rectangle((1, 12, 5, 16), fill=(182, 122, 57, 255))
            icon.save(file)
            matcher = BobberMatcher((file,))
            y, x = np.indices((120, 160))
            water = np.empty((120, 160, 3), dtype=np.uint8)
            waves = 30 + 18 * np.sin(x / 8 + y / 12)
            for channel, offset in enumerate((0, 16, 22)):
                water[..., channel] = waves + offset
            for size, light in ((21, .5), (27, .7), (31, 1.0), (39, .6)):
                scene = Image.fromarray(water)
                scaled = icon.resize((size, size), Image.Resampling.BICUBIC)
                rgba = np.asarray(scaled).copy()
                rgba[..., :3] = (rgba[..., :3] * light).astype(np.uint8)
                scaled = Image.fromarray(rgba)
                scene.paste(scaled, (65, 40), scaled.getchannel("A"))
                hit = matcher.find(np.asarray(scene), water)
                self.assertIsNotNone(hit, (size, light))
                self.assertLessEqual(abs(hit.x - (65 + size//2)) + abs(hit.y - (40 + size//2)), 5)
            self.assertIsNone(matcher.find(water))


if __name__ == "__main__":
    unittest.main()

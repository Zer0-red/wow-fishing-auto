import hashlib
import io
import os
import pathlib
import sys
import tempfile
import unittest
import wave
from unittest.mock import patch

import numpy as np

from audio_capture import AudioCapture, _capture_audio
from splash_matcher import SplashMatcher
from splash_references import original_splash_clips
from windows_process_audio import CAPTURE_RATE, ProcessLoopbackSource, activation_params


def sound(rate, kind="splash"):
    time = np.arange(int(rate * .54)) / rate
    rng = np.random.default_rng(42)
    if kind == "splash":
        noise = rng.normal(0, .4, len(time))
        sweep = np.sin(2 * np.pi * (3900 * time - 3100 * time**2)) * .7
        burst = (noise + sweep) * np.exp(-6 * time)
        burst += .4 * np.sin(2 * np.pi * 730 * time) * np.exp(-7 * np.abs(time-.22))
        return burst * .5
    if kind == "notification":
        return .7 * np.sin(2 * np.pi * 830 * time) * np.exp(-2 * time)
    return rng.normal(0, .3, len(time))


def wavfile(path, pcm, rate, channels=1):
    with wave.open(str(path), "wb") as w:
        w.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        w.writeframes((np.clip(pcm, -.999, .999) * 32768).astype("<i2").tobytes())


def best_score(matcher, pcm):
    matcher.reset()
    scores = []
    for i in range(0, len(pcm), 2205):
        score = matcher.feed(pcm[i:i+2205])
        if score is not None:
            scores.append(score)
    return max(scores, default=-1)


class TestSplash(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=".")
        self.sample = pathlib.Path(self.temp.name) / "clip.wav"
        wavfile(self.sample, sound(48000), 48000)

    def tearDown(self):
        self.temp.cleanup()

    def test_splash_matches_at_lower_volume_across_chunks(self):
        matcher = SplashMatcher(self.sample, CAPTURE_RATE)
        # Reproduce the same sample-rate conversion for a 48 kHz reference.
        samples = sound(48000)
        indices = np.arange(round(len(samples) * CAPTURE_RATE / 48000)) * 48000 / CAPTURE_RATE
        # Replay the splash at roughly -28 dB, quantized like WASAPI's 16-bit stream.
        live = np.interp(indices, np.arange(len(samples)), samples) * .04
        live = np.round(live * 32768) / 32768
        for offset in (130, 501, 2679):
            signal = np.concatenate((np.zeros(offset), live, np.zeros(3000)))
            self.assertGreater(best_score(matcher, signal), .86)

    def test_loud_unrelated_sounds_do_not_match(self):
        matcher = SplashMatcher(self.sample, CAPTURE_RATE)
        for tone in ("notification", "noise"):
            self.assertLess(best_score(matcher, sound(CAPTURE_RATE, tone)), .86)
        self.assertEqual(best_score(matcher, np.zeros(CAPTURE_RATE)), -1)
        dither = np.random.default_rng(42).integers(-1, 2, CAPTURE_RATE) / 32768
        self.assertEqual(best_score(matcher, dither), -1)

    def test_matcher_accepts_more_than_one_reference(self):
        second = self.sample.with_name("second.wav")
        reference = sound(CAPTURE_RATE, "noise")
        wavfile(second, reference, CAPTURE_RATE)
        matcher = SplashMatcher((self.sample, second), CAPTURE_RATE, trim_reference=False)
        signal = np.concatenate((np.zeros(901), reference * .55, np.zeros(2205)))
        self.assertLess(best_score(SplashMatcher(self.sample, CAPTURE_RATE), signal), .66)
        self.assertGreater(best_score(matcher, signal), .66)

    def test_reference_download_checks_hash_and_reuses_cache(self):
        data = self.sample.read_bytes()
        oid = hashlib.sha1(f"blob {len(data)}\0".encode("ascii") + data).hexdigest()
        manifest = (("fishbite.wav", len(data), oid),)
        cache = self.sample.parent / "cache"

        with patch("splash_references._CLIPS", manifest):
            with patch("splash_references.urlopen", return_value=io.BytesIO(b"x" * len(data))):
                with self.assertRaisesRegex(RuntimeError, "did not match"):
                    original_splash_clips(cache)
                self.assertFalse((cache / "fishbite.wav").exists())

            with patch("splash_references.urlopen", side_effect=lambda *a, **k: io.BytesIO(data)) as get:
                path, = original_splash_clips(cache)
                self.assertEqual(path.read_bytes(), data)
                self.assertEqual(original_splash_clips(cache), (path,))
                get.assert_called_once()
                path.write_bytes(b"damaged")
                original_splash_clips(cache)
                self.assertEqual(path.read_bytes(), data)
                self.assertEqual(get.call_count, 2)

    def test_reference_errors(self):
        with self.assertRaisesRegex(ValueError, "Could not read"):
            SplashMatcher(self.sample.with_name("absent.wav"), CAPTURE_RATE)
        wavfile(self.sample, np.zeros(4000), CAPTURE_RATE)
        with self.assertRaisesRegex(ValueError, "silent"):
            SplashMatcher(self.sample, CAPTURE_RATE)

    def test_backend_preserves_leftover_samples(self):
        pcm = np.array([[16384, 0], [8192, 8192], [0, -8192], [4096, 4096]], dtype="<i2")
        class Backend:
            def read_packet(self):
                return pcm.tobytes()
        source = ProcessLoopbackSource(123, backend=Backend())
        np.testing.assert_array_equal(source.record(3), [.25, .25, -.125])
        self.assertEqual(source.record(1)[0], .125)
        params = activation_params(123).ProcessLoopbackParams
        self.assertEqual((params.TargetProcessId, params.ProcessLoopbackMode), (123, 0))

    def test_discard_clears_buffer_and_does_not_wait_for_more_audio(self):
        from unittest.mock import Mock, call

        old = np.array([[16384, 0], [8192, 8192]], dtype="<i2").tobytes()
        fresh = np.array([[4096, 4096]], dtype="<i2").tobytes()
        backend = Mock()
        backend.read_packet.side_effect = [old, old, None, fresh]
        source = ProcessLoopbackSource(123, backend=backend)
        self.assertEqual(source.record(1)[0], .25)
        source.discard_pending()
        self.assertEqual(source.record(1)[0], .125)
        self.assertEqual(backend.read_packet.call_args_list, [call(), call(wait=False), call(wait=False), call()])

    def test_windows_recasts_without_reopening_audio(self):
        import soundcheck
        from unittest.mock import Mock

        cfg = dict(soundcheck.DEFAULTS, settle=0, reaction_min=.1, reaction_max=.1,
                   loot_min=.2, loot_max=.2, recast_min=.3, recast_max=.3)
        bot = soundcheck.Fisher(cfg)
        bot.game_pid = 123
        audio = Mock()
        audio.read_samples.return_value = np.zeros(2205)
        events = []
        audio.open.side_effect = lambda: events.append("open")
        audio.discard_pending.side_effect = lambda: events.append("discard")
        audio.close.side_effect = lambda: events.append("close")

        def press(*_):
            events.append("key")
            if events.count("key") == 3:
                bot.stop()
            return True

        matcher = Mock()
        matcher.feed.return_value = .95
        ticks = []

        def tick(seconds):
            ticks.append((bot.status, seconds))
            return True

        with patch.object(bot, "_wait_for_game", return_value=True), patch.object(bot, "_press_if_active", press):
            with patch.object(bot, "_tick", tick):
                bot._loop(audio, Mock(), "f", matcher, .66)

        self.assertEqual(events, ["open", "key", "key", "discard", "key"])
        self.assertEqual(ticks, [("Splash! Reeling in", .1), ("Waiting for loot...", .2),
                                 ("Preparing next cast...", .3)])
        self.assertEqual((bot.casts, bot.bites), (2, 1))

    def test_retry_skips_the_wait_without_counting_a_timeout(self):
        import soundcheck
        from unittest.mock import Mock

        with self.assertRaisesRegex(ValueError, "reserved"):
            soundcheck.parse_key("F9")

        bot = soundcheck.Fisher(dict(soundcheck.DEFAULTS, settle=0))
        bot.game_pid = 123
        self.assertIsNone(bot.request_retry())
        self.assertFalse(bot.retry_requested)
        audio = Mock()
        matcher = Mock()
        events = []

        def read():
            self.assertTrue(bot.listening)
            bot.request_retry()
            return np.zeros(2205)

        def press(*_):
            events.append("key")
            if len(events) == 2:
                bot.stop()
            return True

        audio.read_samples.side_effect = read
        with patch.object(bot, "_wait_for_game", return_value=True), patch.object(bot, "_press_if_active", press):
            with patch.object(bot, "_tick", side_effect=AssertionError("Retry should skip the recast delay")):
                bot._loop(audio, Mock(), "f", matcher, .66)

        self.assertEqual((bot.casts, bot.misses, bot.bites), (2, 0, 0))
        self.assertFalse(bot.retry_requested)
        self.assertFalse(bot.listening)
        audio.open.assert_called_once_with()
        audio.discard_pending.assert_called_once_with()
        matcher.feed.assert_not_called()

    def test_child_uses_process_capture_without_device_fallback(self):
        from unittest.mock import MagicMock
        connection = MagicMock()
        connection.recv.side_effect = ["open", "read", "discard", "close", EOFError()]
        with patch("audio_capture.open_loopback") as output, patch("windows_process_audio.ProcessLoopbackSource") as process:
            process.return_value.__enter__.return_value.record.return_value = np.zeros(2205)
            _capture_audio(connection, "", CAPTURE_RATE, 2205, 123)
            process.assert_called_once_with(123)
            output.assert_not_called()
            process.return_value.__enter__.return_value.discard_pending.assert_called_once_with()
            self.assertEqual(connection.send.call_count, 5)
            self.assertEqual(len(connection.send.call_args_list[2].args[0][1]), 2205)

    @unittest.skipUnless(sys.platform == "win32", "requires Windows process APIs")
    def test_windows_capture_failure_prevents_cast_and_checks_pid(self):
        import soundcheck
        from unittest.mock import Mock

        with self.assertRaisesRegex(RuntimeError, "does not belong"):
            soundcheck.verify_wow_process(os.getpid())
        bot = soundcheck.Fisher(dict(soundcheck.DEFAULTS))
        audio = Mock()
        audio.open.side_effect = RuntimeError("no process audio")
        controller = Mock()
        with patch.object(bot, "_wait_for_game", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "no process audio"):
                bot._loop(audio, controller, "f", None, None)
        controller.press.assert_not_called()
        with patch.object(soundcheck, "focused_game_pid", return_value=124):
            with self.assertRaisesRegex(RuntimeError, "process changed"):
                soundcheck.game_focused(bot.cfg, 123)

    @unittest.skipUnless(sys.platform == "win32" and os.getenv("WOWFISH_NATIVE_AUDIO_TEST") == "1",
                         "enable WOWFISH_NATIVE_AUDIO_TEST for real WASAPI capture")
    def test_real_capture_of_silent_test_process(self):
        with AudioCapture("", CAPTURE_RATE, 2205, lambda: False, game_pid=os.getpid()) as audio:
            audio.wait_ready()
            audio.open()
            samples = audio.read_samples()
            self.assertEqual(samples.shape, (2205,))
            self.assertLess(float(np.max(np.abs(samples))), 0.0002)
            audio.discard_pending()
            self.assertEqual(audio.read_samples().shape, (2205,))
            audio.close()
            audio.open()
            self.assertEqual(audio.read_samples().shape, (2205,))
            audio.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

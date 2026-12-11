"""Adapt the upstream OpenCV gear detector to RGB captures and cast confirmation."""

from dataclasses import dataclass

import numpy as np

from bobber_cv.calibrate import calibrate_icon_scale
from bobber_cv.matcher import ICON_THRESHOLD, IconMatcher
from bobber_cv.region import Region
from bobber_cv.template import load_icon_templates, template_for_size


class SearchInterrupted(Exception):
    """The user stopped, paused, or moved focus during a size scan."""


class CalibrationExpired(Exception):
    """The initial size scan exceeded its separate, bounded time allowance."""


@dataclass(frozen=True)
class Gear:
    x: int
    y: int
    size: int
    score: float


class BobberMatcher:
    """Calibrate once, reuse size and threshold, and track near the last match.

    The matching, alpha mask, gold check, scale sweep, and threshold calculation
    come from wow-fishing-forever. This adapter keeps this app's RGB capture and
    two-frame confirmation, including the guard against an old bobber.
    """

    def __init__(self, files):
        self.templates = load_icon_templates(tuple(files))
        if not self.templates:
            raise ValueError("No gold gear templates available")
        self.matcher = None
        self.threshold = ICON_THRESHOLD
        self.last_size = None
        self.calibration = None
        self._recalibrate = False
        self.begin_cast(None)

    @property
    def needs_calibration(self):
        return self.matcher is None or self._recalibrate

    def request_calibration(self):
        """Recheck size after recovery retries, not merely two empty frames."""
        self._recalibrate = True

    def begin_cast(self, before):
        self._before_input = before
        self._before = before
        self._blocked = None
        self._absent = 0
        self._region = None

    @staticmethod
    def _bgr(frame):
        return np.ascontiguousarray(frame[..., ::-1])

    @staticmethod
    def _gear(match):
        return Gear(match.x, match.y, match.size, match.score)

    def find(self, current, previous=None, *, progress=None):
        """Find a new gear, excluding one visible at the same spot before casting."""
        if previous is not None and previous is not self._before_input:
            self.begin_cast(previous)
        if self._before is not None and current.shape != self._before.shape:
            return None
        if self._blocked is not None:
            if self.track(current, self._blocked) is None:
                self._absent += 1
                if self._absent >= 2:
                    # A later gear may return at these coordinates, but not in
                    # the frame that established the old gear's disappearance.
                    self._before = current.copy()
                    self._blocked = None
                    self._region = None
                    return None
            else:
                self._absent = 0

        hit = self._find_candidate(current, progress)
        if hit is None:
            self._region = None
            return None

        if self._before is not None:
            old = self.track(self._before, hit)
            if old is not None and max(abs(old.x-hit.x), abs(old.y-hit.y)) <= hit.size:
                self._blocked = old
                return None
        h, w = current.shape[:2]
        self._region = Region.around(hit.x, hit.y, w, h)
        return hit

    def _find_candidate(self, current, progress):
        bgr = self._bgr(current)
        hit = None
        if self.matcher is not None and not self._recalibrate:
            match = self.matcher.match(bgr, self._region)
            if match.accepted(self.threshold):
                hit = self._gear(match)
        if hit is None and self.needs_calibration:
            cal = calibrate_icon_scale(bgr, self.templates, progress=progress)
            if cal.valid:
                self.calibration = cal
                self.last_size = cal.icon_size_px
                self.threshold = cal.suggested_threshold()
                self.matcher = IconMatcher(template_for_size(self.templates, cal.icon_size_px))
                self._recalibrate = False
                hit = Gear(cal.x, cal.y, cal.icon_size_px, cal.score)
        return hit

    def track(self, frame, gear):
        """Use the calibrated size in a small box; never switch to a distant UI gear."""
        matcher = self.matcher
        if matcher is None or matcher.template.size != gear.size:
            matcher = IconMatcher(template_for_size(self.templates, gear.size))
        h, w = frame.shape[:2]
        # Upstream's 10% box works on game windows. Keep at least a full
        # template on each side for small windows and test crops as well.
        margin = max(0.10, gear.size / w, gear.size / h)
        match = matcher.match(self._bgr(frame), Region.around(gear.x, gear.y, w, h, margin))
        if match.accepted(self.threshold):
            return self._gear(match)
        return None

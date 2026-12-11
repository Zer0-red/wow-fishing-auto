"""Optional red bobber marker matching from a local reference image."""

import cv2
import numpy as np
from PIL import Image

from bobber_cv.region import Region
from bobber_vision import BobberMatcher, Gear


MIN_SCORE = 0.76


def red_detail(rgb):
    channels = rgb.astype(np.float32)
    red, green, blue = channels.transpose(2, 0, 1)
    return np.where(red >= 90, np.maximum(0, red - np.maximum(green, blue) - 25) / 200, 0)


class MarkerMatcher(BobberMatcher):
    """Use the same cast and stale-marker guards as the gold gear matcher."""

    def __init__(self, path):
        try:
            with Image.open(path) as image:
                w, h = image.size
                if not (24 <= w <= 256 and 24 <= h <= 256):
                    raise ValueError("Use a close-up of the red marker, 24–256 pixels per side.")
                # The close-up includes the bottom of the label across its top.
                crop = image.convert("RGB").crop((round(w * .05), round(h * .10), round(w * .96), h))
                self.reference = red_detail(np.asarray(crop))
        except OSError as error:
            raise ValueError(f"Could not open the red marker reference: {path}") from error
        if self.reference.var() < .001:
            raise ValueError("The reference needs a visible red marker.")
        self.last_size = None
        self._recalibrate = False
        self._scaled = {}
        self.begin_cast(None)

    @property
    def needs_calibration(self):
        return self.last_size is None or self._recalibrate

    def _find_candidate(self, frame, progress):
        if not self.needs_calibration:
            return self._match(frame, self._region, (self.last_size,))
        width = self.reference.shape[1]
        # Try nearby scales from the supplied close-up first. Once found,
        # later casts use the measured size without repeating this search.
        sizes = sorted(range(round(width * .70), round(width * 1.25) + 1, 2),
                       key=lambda size: abs(size - width))
        hit = self._match(frame, None, sizes, progress)
        if hit is not None:
            self.last_size = hit.size
            self._recalibrate = False
        return hit

    def track(self, frame, gear):
        h, w = frame.shape[:2]
        region = Region.around(gear.x, gear.y, w, h, max(.10, gear.size / min(w, h)))
        return self._match(frame, region, (gear.size,))

    def _match(self, frame, region, sizes, progress=None):
        h, w = frame.shape[:2]
        x0, y0, x1, y1 = region.to_box(w, h) if region else (0, 0, w, h)
        detail = red_detail(frame[y0:y1, x0:x1])
        integral = cv2.integral(detail, sdepth=cv2.CV_64F)
        squared = cv2.integral(detail * detail, sdepth=cv2.CV_64F)
        for index, size in enumerate(sizes, 1):
            if size > min(detail.shape):
                continue
            if size not in self._scaled:
                self._scaled[size] = cv2.resize(self.reference, (size, size), interpolation=cv2.INTER_AREA)
            scores = cv2.matchTemplate(detail, self._scaled[size], cv2.TM_CCOEFF_NORMED)
            total = self._window_sum(integral, size)
            variance = self._window_sum(squared, size) - total * total / (size * size)
            # Normalised correlation is unstable on nearly flat patches.
            scores[(variance < .001 * size * size) | ~np.isfinite(scores)] = -1
            _, score, _, (x, y) = cv2.minMaxLoc(scores)
            if progress is not None:
                progress(index / len(sizes), None)
            if score >= MIN_SCORE:
                return Gear(x0 + x + size // 2, y0 + y + size // 2, size, score)
        return None

    @staticmethod
    def _window_sum(integral, size):
        return integral[size:, size:] - integral[:-size, size:] - integral[size:, :-size] + integral[:-size, :-size]

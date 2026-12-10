"""Find a newly visible gold interact gear using masked template correlation."""

from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter

# Search multiple UI scales without stretching the game screenshot.
SIZES = (24, 26, 22, 28, 20, 30, 18, 33, 36, 40, 45, 50, 56, 64, 72, 81, 92, 103)
MIN_SCORE = 0.76
MAX_CANDIDATES = 6000


@dataclass(frozen=True)
class Gear:
    x: int
    y: int
    size: int
    score: float


def _gold(frame):
    red = frame[..., 0].astype(np.int16)
    blue = frame[..., 2].astype(np.int16)
    return (red >= 135) & (red - blue >= 52) & (frame[..., 1].astype(np.int16) - blue >= 18)


class GearTemplate:
    def __init__(self, source, size):
        self.size = size
        rgba = np.asarray(source.resize((size, size), Image.Resampling.BICUBIC))
        opaque = np.asarray(source.getchannel("A").resize((size, size), Image.Resampling.NEAREST)) == 255
        coords = np.argwhere(opaque)
        if len(coords) > 160:
            coords = coords[np.linspace(0, len(coords) - 1, 160, dtype=int)]
        self.dy, self.dx = coords.T
        self.pattern = rgba[self.dy, self.dx, :3].astype(np.float32)
        self.pattern -= self.pattern.mean(axis=0)
        self.pattern /= max(1e-6, float(np.linalg.norm(self.pattern)))

        gold = opaque & _gold(rgba)
        solid = np.asarray(Image.fromarray(gold.astype(np.uint8) * 255).filter(ImageFilter.MinFilter(3)))
        points = np.argwhere(solid > 0) if np.count_nonzero(solid) >= 3 else np.argwhere(gold)
        if len(points) < 3:
            raise ValueError(f"Gear template at {size} pixels does not have enough gold")
        center = np.array([size / 2, size / 2])
        anchors = [int(np.argmin(((points - center) ** 2).sum(axis=1)))]
        for _ in range(2):
            distances = ((points[:, None] - points[anchors]) ** 2).sum(axis=2)
            anchors.append(int(np.argmax(distances.min(axis=1))))
        self.anchors = points[anchors]

    def scores(self, frame, y, x):
        values = frame[y[:, None] + self.dy, x[:, None] + self.dx, :3].astype(np.float32)
        is_gold = (values[..., 0] - values[..., 2]).mean(axis=1) >= 31
        values -= values.mean(axis=1, keepdims=True)
        norms = np.sqrt(np.einsum("ijk,ijk->i", values, values))
        correlation = np.einsum("ijk,jk->i", values, self.pattern) / np.maximum(norms, 1e-6)
        return np.where(is_gold, correlation, -1)

    def candidates(self, gold):
        h, w = gold.shape
        rows, cols = h - self.size + 1, w - self.size + 1
        if rows < 1 or cols < 1:
            return np.empty(0, dtype=int), np.empty(0, dtype=int)
        slices = [gold[y:y + rows, x:x + cols] for y, x in self.anchors]
        eligible = slices[0] & slices[1] & slices[2]
        if np.count_nonzero(eligible) > MAX_CANDIDATES:
            return np.empty(0, dtype=int), np.empty(0, dtype=int)
        return np.nonzero(eligible)


class BobberMatcher:
    def __init__(self, files):
        sources = []
        for path in files:
            with Image.open(path) as image:
                sources.append(image.convert("RGBA"))
        if not sources:
            raise ValueError("No gold gear templates available")
        sources.sort(key=lambda im: im.width)
        self.templates = [
            GearTemplate(next((im for im in sources if im.width >= n), sources[-1]), n)
            for n in SIZES
        ]
        self.last_size = None

    def find(self, current, previous=None):
        """Return a gear which was not present at this position before the cast."""
        if previous is not None and current.shape != previous.shape:
            return None
        gold = _gold(current)
        templates = self.templates
        if self.last_size is not None:
            templates = sorted(templates, key=lambda source: abs(source.size - self.last_size))
        for template in templates:
            ys, xs = template.candidates(gold)
            if not len(ys):
                continue
            best = None
            for i in range(0, len(ys), 256):
                y, x = ys[i:i + 256], xs[i:i + 256]
                scores = template.scores(current, y, x)
                candidates = scores >= MIN_SCORE
                if previous is not None and candidates.any():
                    old_scores = template.scores(previous, y[candidates], x[candidates])
                    candidates[candidates] = old_scores < MIN_SCORE - .07
                if candidates.any():
                    score_index = np.argmax(np.where(candidates, scores, -1))
                    hit = Gear(int(x[score_index]) + template.size // 2,
                               int(y[score_index]) + template.size // 2,
                               template.size, float(scores[score_index]))
                    if best is None or hit.score > best.score:
                        best = hit
            if best is not None:
                self.last_size = best.size
                return best
        return None

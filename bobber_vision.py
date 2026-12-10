"""Find a newly visible gold interact gear using masked template correlation."""

from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter

# Search multiple UI scales without stretching the game screenshot.
SIZES = tuple(range(18, 41)) + tuple(range(42, 65, 2)) + tuple(range(68, 105, 4))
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
    # Relative warmth survives dimming and water reflections better than
    # requiring three exact bright-gold pixels. Shape scoring remains strict.
    return (red >= 65) & (red - blue >= 16) & (frame[..., 1].astype(np.int16) - blue >= 4)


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

        grey = Image.fromarray(rgba[..., :3]).convert("L")
        texture = np.asarray(grey.filter(ImageFilter.MaxFilter(3))).astype(np.int16)
        texture -= np.asarray(grey.filter(ImageFilter.MinFilter(3))).astype(np.int16)
        edges = np.argwhere(opaque & (texture >= 30))
        if not len(edges):
            edges = coords
        chosen = [int(np.argmax(texture[edges[:, 0], edges[:, 1]]))]
        for _ in range(2):
            distances = ((edges[:, None] - edges[chosen]) ** 2).sum(axis=2)
            chosen.append(int(np.argmax(distances.min(axis=1))))
        self.edge_anchors = edges[chosen]

    def scores(self, frame, y, x, *, coarse=False):
        dy, dx, pattern = self.dy, self.dx, self.pattern
        if coarse:
            take = np.linspace(0, len(dy) - 1, min(24, len(dy)), dtype=int)
            dy, dx = dy[take], dx[take]
            pattern = pattern[take].copy()
            pattern -= pattern.mean(axis=0)
            pattern /= max(float(np.linalg.norm(pattern)), 1e-6)
        values = frame[y[:, None] + dy, x[:, None] + dx, :3].astype(np.float32)
        is_gold = (values[..., 0] - values[..., 2]).mean(axis=1) >= 12
        values -= values.mean(axis=1, keepdims=True)
        norms = np.sqrt(np.einsum("ijk,ijk->i", values, values))
        correlation = np.einsum("ijk,jk->i", values, pattern) / np.maximum(norms, 1e-6)
        return np.where(is_gold, correlation, -1)

    def candidates(self, gold, edges):
        h, w = gold.shape
        rows, cols = h - self.size + 1, w - self.size + 1
        if rows < 1 or cols < 1:
            return np.empty(0, dtype=int), np.empty(0, dtype=int)
        slices = [gold[y:y + rows, x:x + cols] for y, x in self.anchors]
        # At least two anchors may land anywhere within a 3x3 neighbourhood.
        eligible = ((slices[0] & slices[1]) | (slices[0] & slices[2]) | (slices[1] & slices[2]))
        outlines = [edges[y:y + rows, x:x + cols] for y, x in self.edge_anchors]
        eligible &= ((outlines[0] & outlines[1]) | (outlines[0] & outlines[2]) | (outlines[1] & outlines[2]))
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
        gold = np.asarray(Image.fromarray(_gold(current).astype(np.uint8) * 255).filter(
            ImageFilter.MaxFilter(3))) > 0
        grey = Image.fromarray(current).convert("L")
        contrast = np.asarray(grey.filter(ImageFilter.MaxFilter(3))).astype(np.int16)
        contrast -= np.asarray(grey.filter(ImageFilter.MinFilter(3))).astype(np.int16)
        edges = np.asarray(Image.fromarray((contrast >= 8).astype(np.uint8) * 255).filter(
            ImageFilter.MaxFilter(3))) > 0
        preferred = self.last_size if self.last_size is not None else 26
        templates = sorted(self.templates, key=lambda source: abs(source.size - preferred))
        for template in templates:
            ys, xs = template.candidates(gold, edges)
            if not len(ys):
                continue
            if len(ys) > MAX_CANDIDATES:
                # Reflections can produce a large warm region. Rank candidates
                # by coarse shape instead of abandoning this icon size.
                coarse = np.empty(len(ys), dtype=np.float32)
                for i in range(0, len(ys), 2048):
                    coarse[i:i + 2048] = template.scores(
                        current, ys[i:i + 2048], xs[i:i + 2048], coarse=True)
                selected = np.argpartition(coarse, -MAX_CANDIDATES)[-MAX_CANDIDATES:]
                ys, xs = ys[selected], xs[selected]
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

    def track(self, frame, gear):
        """Look only near the last confirmed gear; do not jump to a UI icon."""
        radius = max(4, gear.size // 3)
        x0, y0 = max(0, gear.x - gear.size // 2 - radius), max(0, gear.y - gear.size // 2 - radius)
        x1 = min(frame.shape[1], gear.x + gear.size // 2 + radius + 1)
        y1 = min(frame.shape[0], gear.y + gear.size // 2 + radius + 1)
        crop = frame[y0:y1, x0:x1]
        for template in sorted(self.templates, key=lambda t: abs(t.size - gear.size)):
            if abs(template.size - gear.size) > 2:
                continue
            rows, cols = crop.shape[0] - template.size + 1, crop.shape[1] - template.size + 1
            if rows <= 0 or cols <= 0:
                continue
            ys, xs = np.indices((rows, cols))
            scores = template.scores(crop, ys.ravel(), xs.ravel())
            best = int(np.argmax(scores))
            if scores[best] >= MIN_SCORE:
                return Gear(x0 + int(xs.ravel()[best]) + template.size // 2,
                            y0 + int(ys.ravel()[best]) + template.size // 2,
                            template.size, float(scores[best]))
        return None

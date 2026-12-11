# Adapted from rsamf/wow-fishing-forever at b1b88a35c9d2446806e1c8e2bbce3db85844f1c2.
# Copyright (c) 2019-2026 Richard Franklin. MIT license: see LICENSE in this folder.

"""Interact-icon templates: the gold gear sprites with their alpha channel as the match mask."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import cv2
import numpy as np

from pathlib import Path


@dataclass(frozen=True)
class IconTemplate:
    native_size: int  # sprite the pixels came from: 29 | 42 | 53 | 79 | 103
    size: int  # side in pixels after resizing
    bgr: np.ndarray  # (size, size, 3) uint8
    mask: np.ndarray  # (size, size) uint8, 255 where the sprite is fully opaque


def load_icon_templates(files: Sequence[Path]) -> tuple[IconTemplate, ...]:
    out: list[IconTemplate] = []
    for file in files:
        rgba = cv2.imread(str(file), cv2.IMREAD_UNCHANGED)
        if rgba is None or rgba.ndim != 3 or rgba.shape[2] != 4:
            raise FileNotFoundError(f"missing or non-RGBA icon asset: {file}")
        bgr = np.ascontiguousarray(rgba[:, :, :3])
        # Fully opaque pixels only: the sprite carries a soft dark drop shadow (alpha 1-254,
        # ~40% of its box) that the game blends into the scene. Over bright water that shadow is
        # barely visible, and matching it capped a real gear at ~0.57 so a UI ring won.
        mask = (rgba[:, :, 3] == 255).astype(np.uint8) * 255
        out.append(IconTemplate(rgba.shape[1], rgba.shape[1], bgr, mask))
    return tuple(out)


def resize_template(t: IconTemplate, size: int) -> IconTemplate:
    if size == t.size:
        return t
    interp = cv2.INTER_AREA if size < t.size else cv2.INTER_CUBIC
    bgr = cv2.resize(t.bgr, (size, size), interpolation=interp)
    mask = cv2.resize(t.mask, (size, size), interpolation=cv2.INTER_NEAREST)
    return IconTemplate(t.native_size, size, bgr, mask)


def template_for_size(templates: Sequence[IconTemplate], size: int) -> IconTemplate:
    """Smallest native sprite at least `size` wide (downscaling keeps detail), else the largest."""
    by_size = sorted(templates, key=lambda t: t.native_size)
    chosen = next((t for t in by_size if t.native_size >= size), by_size[-1])
    return resize_template(chosen, size)

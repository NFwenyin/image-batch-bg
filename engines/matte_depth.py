"""Adjustable matting depth: refines hair and body edges via the alpha channel.

This module is a pure post-processing step applied AFTER the original model
inference. When depth == 50 (the default) the input is returned byte-for-byte
unchanged, so the default look is exactly the same as the unmodified engines.

    depth < 50  -> keep more semi-transparent edge / hair detail
    depth = 50  -> untouched (default)
    depth > 50  -> tighten edges, remove more fringe

The gamma curve only touches partially-transparent pixels; solid foreground and
solid background stay untouched, which keeps faces and clean edges stable.
"""

import cv2
import numpy as np
from PIL import Image

DEFAULT_DEPTH = 50


def adjust_matte_depth(rgba, depth):
    """Return a new RGBA image with edges refined according to ``depth``.

    ``depth`` is an integer in [0, 100]; 50 means no change.
    """
    depth = int(depth)
    if depth == DEFAULT_DEPTH or rgba is None:
        return rgba

    arr = np.array(rgba)
    if arr.shape[2] < 4:
        return rgba

    alpha = arr[:, :, 3].astype(np.float32) / 255.0

    # 50 -> gamma 1.0 (identity); 0 -> 0.4 (keep more hair); 100 -> 1.6 (tighter)
    gamma = 1.0 + (depth - DEFAULT_DEPTH) / 50.0 * 0.6
    adjusted = np.power(alpha, gamma)
    arr[:, :, 3] = np.clip(adjusted * 255.0, 0, 255).astype(np.uint8)

    # A light morphological touch on the outer edge makes the slider visibly
    # affect thin hair strands. Radius scales 0..2 px with |depth - 50|.
    delta = depth - DEFAULT_DEPTH
    radius = int(abs(delta) / 50.0 * 2)
    if radius > 0:
        kernel = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE, (radius * 2 + 1, radius * 2 + 1)
        )
        if delta < 0:
            arranged = cv2.dilate(arr[:, :, 3], kernel, iterations=1)
        else:
            arranged = cv2.erode(arr[:, :, 3], kernel, iterations=1)
        # Blend so the effect is gradual rather than a hard cut.
        weight = abs(delta) / 50.0 * 0.6
        arr[:, :, 3] = (
            arr[:, :, 3].astype(np.float32) * (1.0 - weight)
            + arranged.astype(np.float32) * weight
        ).clip(0, 255).astype(np.uint8)

    return Image.fromarray(arr, "RGBA")

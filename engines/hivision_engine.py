"""HivisionIDPhotos MODNet matting, copied 1:1 from the upstream project.

Source: Zeyi-Lin/HivisionIDPhotos
    hivision/creator/human_matting.py
    hivision/creator/tensor2numpy.py
License: Apache-2.0
"""

import os

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image

_SESSIONS = {}


def _session(model_path):
    if model_path not in _SESSIONS:
        _SESSIONS[model_path] = ort.InferenceSession(
            model_path, providers=["CPUExecutionProvider"]
        )
    return _SESSIONS[model_path]


def _image2bgr(input_image):
    if len(input_image.shape) == 2:
        input_image = input_image[:, :, None]
    if input_image.shape[2] == 1:
        return np.repeat(input_image, 3, axis=2)
    if input_image.shape[2] == 4:
        return input_image[:, :, 0:3]
    return input_image


def _read_modnet_image(input_image, ref_size=512):
    im = Image.fromarray(np.uint8(input_image))
    width, length = im.size[0], im.size[1]
    im = np.asarray(im)
    im = _image2bgr(im)
    im = cv2.resize(im, (ref_size, ref_size), interpolation=cv2.INTER_AREA)
    im = (im / 255.0 - 0.5) / 0.5
    im = im.transpose((2, 0, 1))
    im = np.asarray(im, dtype=np.float32)
    return im[None, :, :, :], width, length


def _hollow_out_fix(src):
    """Upstream HivisionIDPhotos hollow-out repair."""
    b, g, r, a = cv2.split(src)
    src_bgr = cv2.merge((b, g, r))

    add_area = np.zeros((10, a.shape[1]), np.uint8)
    a = np.vstack((add_area, a, add_area))
    add_area = np.zeros((a.shape[0], 10), np.uint8)
    a = np.hstack((add_area, a, add_area))

    _, a_threshold = cv2.threshold(a, 127, 255, 0)
    a_erode = cv2.erode(
        a_threshold,
        kernel=cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)),
        iterations=3,
    )
    contours, _ = cv2.findContours(
        a_erode, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE
    )
    if not contours:
        return src
    contours = list(contours)
    contours.sort(key=lambda c: cv2.contourArea(c), reverse=True)
    a_contour = cv2.drawContours(
        np.zeros(a.shape, np.uint8), contours[0], -1, 255, 2
    )

    h, w = a.shape[:2]
    mask = np.zeros([h + 2, w + 2], np.uint8)
    cv2.floodFill(a_contour, mask=mask, seedPoint=(0, 0), newVal=255)
    a = cv2.add(a, 255 - a_contour)
    return cv2.merge((src_bgr, a[10:-10, 10:-10]))


def matting_to_rgba(bgr_image, model_path):
    """Run the exact HivisionIDPhotos MODNet pipeline on a BGR image.

    Returns a PIL RGBA image with the original pixels and the computed alpha.
    """
    if not os.path.exists(model_path):
        raise FileNotFoundError(model_path)

    sess = _session(model_path)
    input_name = sess.get_inputs()[0].name
    output_name = sess.get_outputs()[0].name

    im, width, length = _read_modnet_image(bgr_image, ref_size=512)
    matte = sess.run([output_name], {input_name: im})[0]
    matte = (matte * 255).astype("uint8")
    matte = np.squeeze(matte)
    mask = cv2.resize(matte, (width, length), interpolation=cv2.INTER_AREA)

    b, g, r = cv2.split(np.uint8(bgr_image))
    output_image = cv2.merge((b, g, r, mask))
    output_image = _hollow_out_fix(output_image)
    rgba = cv2.cvtColor(output_image, cv2.COLOR_BGRA2RGBA)
    return Image.fromarray(rgba)

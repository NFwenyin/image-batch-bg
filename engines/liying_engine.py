"""LiYing RMBG-1.4 matting, adapted from the upstream project.

Source: aoguai/LiYing
    src/tool/ImageSegmentation.py
    src/tool/deviceUtils.py
License: AGPL-3.0

The preprocessing, normalization and min-max mask postprocessing are kept
identical to LiYing. The only change is that this class returns an RGBA image
instead of compositing a fixed background colour.
"""

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image


class LiYingRMBG:
    def __init__(self, model_path, model_input_size=(1024, 1024)):
        self.model_path = model_path
        self.model_input_size = model_input_size
        self.session = ort.InferenceSession(
            model_path, providers=["CPUExecutionProvider"]
        )

    def _preprocess(self, bgr_image):
        if len(bgr_image.shape) == 3 and bgr_image.shape[2] == 4:
            bgr_image = cv2.cvtColor(bgr_image, cv2.COLOR_BGRA2BGR)
        rgb_image = Image.fromarray(cv2.cvtColor(bgr_image, cv2.COLOR_BGR2RGB))
        image = rgb_image.resize(self.model_input_size, Image.BILINEAR)
        image = np.array(image).astype(np.float32) / 255.0
        image = (image - 0.5) / 1.0
        image = image.transpose(2, 0, 1)
        return np.expand_dims(image, axis=0)

    def _postprocess(self, result, image_size):
        result = np.squeeze(result)
        result = np.array(
            Image.fromarray(result).resize(image_size, Image.BILINEAR)
        )
        ma = result.max()
        mi = result.min()
        if ma > mi:
            result = (result - mi) / (ma - mi)
        else:
            result = np.zeros_like(result)
        return (result * 255).astype(np.uint8)

    def matting_to_rgba(self, bgr_image):
        """Run the exact LiYing RMBG pipeline on a BGR image.

        Returns a PIL RGBA image with the original pixels and the computed alpha.
        """
        if len(bgr_image.shape) == 3 and bgr_image.shape[2] == 4:
            bgr_image = cv2.cvtColor(bgr_image, cv2.COLOR_BGRA2BGR)

        orig_h, orig_w = bgr_image.shape[:2]
        image_size = (orig_w, orig_h)
        preprocessed = self._preprocess(bgr_image)
        result = self.session.run(
            None, {self.session.get_inputs()[0].name: preprocessed}
        )[0]
        mask = self._postprocess(result, image_size)

        b, g, r = cv2.split(bgr_image)
        bgra = cv2.merge((b, g, r, mask))
        rgba = cv2.cvtColor(bgra, cv2.COLOR_BGRA2RGBA)
        return Image.fromarray(rgba)

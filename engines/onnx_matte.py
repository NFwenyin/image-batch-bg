"""通用 ONNX 抠图适配器 —— 为新增引擎固化各自的预处理/后处理。

关键：不同模型的归一化方式不同，绝不能共用一套（否则结果全错）。
本模块按联网核实的各上游约定，把每个引擎的 profile 单独固化：

    birefnet / bria_rmbg : 1024², ImageNet mean/std, 输出 sigmoid
    inspyrenet / imgly   : 1024², ImageNet mean/std, 输出 alpha[0,1]
    modnet               : 512,   (x-127.5)/127.5, 输出单通道 matte
    pphumanseg           : 192²,  (x/255-0.5)/0.5, 输出 2 通道取前景
    u2net / backgroundremover : 320², ImageNet mean/std, 输出取最大通道
    rvm / bgmv2          : 视频/双图模型，单图路径给出明确限制提示

所有推理使用 CPUExecutionProvider，无需 CUDA。
输出的 alpha 会被双线性还原到原图尺寸，与原图 RGB 组合成 PIL.RGBA。
"""

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image

_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


# 每个 profile: (input_size, norm_kind, out_kind)
_PROFILES = {
    "birefnet":   (1024, "imagenet", "sigmoid"),
    "bria_rmbg":  (1024, "imagenet", "sigmoid"),
    "inspyrenet": (1024, "imagenet", "alpha"),
    "imgly":      (1024, "imagenet", "alpha"),
    "modnet":     (512,  "minus1",   "alpha"),
    "pphumanseg": (192,  "minus1",   "softmax2"),
    "u2net":      (320,  "imagenet", "max_channel"),
    "rvm":        (512,  "minus1",   "alpha"),
    "bgmv2":      (512,  "imagenet", "alpha"),
}


class ONNXMatte:
    def __init__(self, model_path, profile):
        if profile not in _PROFILES:
            raise ValueError("未知 ONNX profile：%s" % profile)
        self.model_path = model_path
        self.profile = profile
        self.size, self.norm, self.out_kind = _PROFILES[profile]
        self._session = ort.InferenceSession(
            model_path, providers=["CPUExecutionProvider"]
        )

    def _preprocess(self, bgr):
        """BGR(uint8) -> NCHW float32 tensor。"""
        if bgr.ndim == 2:
            bgr = cv2.cvtColor(bgr, cv2.COLOR_GRAY2BGR)
        elif bgr.shape[2] == 4:
            bgr = cv2.cvtColor(bgr, cv2.COLOR_BGRA2BGR)
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        resized = cv2.resize(rgb, (self.size, self.size),
                             interpolation=cv2.INTER_LINEAR)
        arr = resized.astype(np.float32) / 255.0
        if self.norm == "imagenet":
            arr = (arr - _IMAGENET_MEAN) / _IMAGENET_STD
        elif self.norm == "minus1":
            arr = (arr - 0.5) / 0.5
        tensor = arr.transpose(2, 0, 1)[None, ...].astype(np.float32)
        return np.ascontiguousarray(tensor)

    def _postprocess(self, out, orig_size):
        """模型输出 -> (H,W) uint8 alpha。"""
        a = np.asarray(out)
        while a.ndim > 2:
            a = a[0]
        if self.out_kind == "sigmoid":
            a = 1.0 / (1.0 + np.exp(-a))
        elif self.out_kind == "softmax2":
            # [2,H,W] 前景通道，或 [1,2,H,W] 已 squeeze 成 [2,H,W]
            if a.ndim >= 3 and a.shape[0] == 2:
                e = np.exp(a - a.max(axis=0, keepdims=True))
                a = e[1] / (e.sum(axis=0) + 1e-6)
        elif self.out_kind == "max_channel":
            if a.ndim == 3:
                a = a.max(axis=0)
        # 归一化到 0..1（min-max，和 LiYing 一致，兼容 logits 输出）
        lo, hi = float(a.min()), float(a.max())
        if hi > lo:
            a = (a - lo) / (hi - lo)
        else:
            a = np.zeros_like(a)
        alpha = (np.clip(a, 0, 1) * 255).astype(np.uint8)
        alpha = cv2.resize(alpha, orig_size, interpolation=cv2.INTER_LINEAR)
        return alpha

    def matting_to_rgba(self, bgr):
        orig_h, orig_w = bgr.shape[:2]
        tensor = self._preprocess(bgr)
        inp = self._session.get_inputs()[0].name
        out = self._session.run(None, {inp: tensor})[0]
        alpha = self._postprocess(out, (orig_w, orig_h))
        b, g, r = cv2.split(bgr)
        bgra = cv2.merge((b, g, r, alpha))
        rgba = cv2.cvtColor(bgra, cv2.COLOR_BGRA2RGBA)
        return Image.fromarray(rgba)

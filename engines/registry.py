"""统一抠图引擎注册表 —— 12 个方案，一个入口。

设计目标
--------
主程序只依赖本模块提供的 ``ENGINES`` / ``build_matte()`` / ``describe()``，
不再关心每个引擎的预处理细节。原有 Hivision(MODNet) 与 LiYing(RMBG-1.4)
两个引擎**完全保留**，在注册表里作为 ``hivision`` / ``liying`` 两项。

许可与可落地性（2026-12 核对，详见 docs/引擎方案可执行报告.md）
----------------------------------------------------------------
每个引擎条目都带 ``license`` 与 ``availability`` 字段：

* ``ready``        模型权重随包或可通过 ONNX Runtime CPU 离线推理，开箱可用。
* ``needs_model``  代码/预处理已就绪，但权重文件需用户自行下载放入 models/。
* ``restricted``   存在许可证或输入条件的硬约束，默认禁用，选择时给出明确提示。

这样做的意义：把"能不能商用""要不要额外下载""是不是 GPL"这些决策显式化，
避免把非商用权重（BRIA RMBG / imgly）或 GPL 代码（RVM）悄悄打进商业包。

引擎清单
--------
内置 2 个（保留）：
    hivision       HivisionIDPhotos · MODNet        Apache-2.0   ready
    liying         LiYing · RMBG-1.4                AGPL-3.0     ready（非商用权重见报告）

新增 10 个（截图来源）：
    birefnet       BiRefNet · general               MIT          needs_model
    inspyrenet     InSPyReNet (transparent-bg)      MIT          needs_model
    modnet         ZHKKKe · MODNet                  Apache-2.0   needs_model
    pphumanseg     PaddleSeg · PP-HumanSeg          Apache-2.0   needs_model
    u2net          xuebinqin · U-2-Net              Apache-2.0   needs_model
    backgroundremover  nadermx · backgroundremover MIT/Apache   needs_model（复用 u2net）
    rvm            PeterL1n · RobustVideoMatting   GPL-3.0      restricted
    bgmv2          PeterL1n · BackgroundMattingV2   MIT          restricted（需背景板）
    bria_rmbg      Bria · RMBG-2.0                  CC BY-NC     restricted（非商用）
    imgly          imgly · background-removal       AGPL-3.0     restricted

每个新引擎的 ``model`` 是 models/ 下的相对文件名；权重到位即可用。
"""

import os

# 原两个引擎的实现（保留，不改动）
from engines.hivision_engine import matting_to_rgba as _hivision_matting
from engines.liying_engine import LiYingRMBG as _LiYingRMBG

# 新增引擎的通用 ONNX 适配器
from engines.onnx_matte import ONNXMatte


# ---------------------------------------------------------------------------
# 引擎定义
# ---------------------------------------------------------------------------
# 字段说明：
#   key          程序内部标识
#   name         下拉框显示名
#   license      许可证（用于合规提示）
#   availability ready / needs_model / restricted
#   model        权重文件相对 models/ 的路径（ready/needs_model 才有）
#   adapter      返回 callable(model_path) -> (bgr -> PIL.RGBA) 的工厂
#   note         选择/不可用时的说明
# ---------------------------------------------------------------------------

def _hivision_factory(model_path):
    return lambda bgr: _hivision_matting(bgr, model_path)


def _liying_factory(model_path):
    rmbg = _LiYingRMBG(model_path)
    return rmbg.matting_to_rgba


def _onnx_factory(profile):
    """为通用 ONNX 适配器生成一个工厂。"""
    def factory(model_path):
        return ONNXMatte(model_path, profile).matting_to_rgba
    return factory


ENGINES = {
    # ---- 原 2 个引擎（完整保留）----
    "hivision": {
        "name": "HivisionIDPhotos · MODNet（内置）",
        "license": "Apache-2.0",
        "availability": "ready",
        "model": os.path.join("models", "hivision_modnet.onnx"),
        "group": "内置引擎",
        "adapter": _hivision_factory,
        "note": "原内置引擎，人像/半身效果稳定，速度快。",
    },
    "liying": {
        "name": "LiYing · RMBG-1.4（内置）",
        "license": "AGPL-3.0 / BRIA 非商用权重",
        "availability": "ready",
        "model": os.path.join("models", "RMBG-1.4-model.onnx"),
        "group": "内置引擎",
        "adapter": _liying_factory,
        "note": "原内置引擎，通用抠图强；权重为 BRIA 非商用许可，商业分发需另行授权。",
    },

    # ---- 新增：可商用、ONNX 可离线（needs_model）----
    "birefnet": {
        "name": "BiRefNet · general-lite（推荐）",
        "license": "MIT",
        "availability": "needs_model",
        "model": os.path.join("models", "birefnet-general.onnx"),
        "group": "商用友好 · MIT / Apache",
        "adapter": _onnx_factory("birefnet"),
        "note": "发丝与半透明边缘优秀；随包权重为官方 general-lite（214MB，GitHub Release v1），"
                "如需全量 general 版可从同一下载源替换同名文件。",
    },
    "inspyrenet": {
        "name": "InSPyReNet · transparent-background",
        "license": "MIT",
        "availability": "needs_model",
        "model": os.path.join("models", "inspyrenet-swin-b.onnx"),
        "group": "商用友好 · MIT / Apache",
        "adapter": _onnx_factory("inspyrenet"),
        "note": "碎发过渡自然；需下载 IS-Net/Swin-B ONNX（社区导出）放入 models/。",
    },
    "modnet": {
        "name": "ZHKKKe · MODNet",
        "license": "Apache-2.0",
        "availability": "needs_model",
        "model": os.path.join("models", "modnet.onnx"),
        "group": "商用友好 · MIT / Apache",
        "adapter": _onnx_factory("modnet"),
        "note": "轻量快速，适合批量人像；需下载 MODNet ONNX（短边 512）放入 models/。",
    },
    "pphumanseg": {
        "name": "PaddleSeg · PP-HumanSeg",
        "license": "Apache-2.0",
        "availability": "needs_model",
        "model": os.path.join("models", "human_segmentation_pphumanseg.onnx"),
        "group": "商用友好 · MIT / Apache",
        "adapter": _onnx_factory("pphumanseg"),
        "note": "CPU 最快（192×192，约 5.9MB）；需下载 OpenCV Zoo 的 PPHumanSeg ONNX。",
    },
    "u2net": {
        "name": "xuebinqin · U-2-Net",
        "license": "Apache-2.0",
        "availability": "needs_model",
        "model": os.path.join("models", "u2net.onnx"),
        "group": "商用友好 · MIT / Apache",
        "adapter": _onnx_factory("u2net"),
        "note": "最成熟的通用基线；需下载 rembg 发布的 u2net.onnx（约 176MB）放入 models/。",
    },
    "backgroundremover": {
        "name": "nadermx · backgroundremover（U2Net）",
        "license": "MIT / Apache-2.0",
        "availability": "needs_model",
        "model": os.path.join("models", "u2net.onnx"),
        "group": "商用友好 · MIT / Apache",
        "adapter": _onnx_factory("u2net"),
        "note": "本质是 U-2-Net 族；本软件直接复用其 u2net ONNX，等价于 u2net 引擎。",
    },

    # ---- 新增：受许可证或输入条件约束（restricted，默认禁用）----
    "rvm": {
        "name": "PeterL1n · RobustVideoMatting",
        "license": "GPL-3.0",
        "availability": "restricted",
        "model": os.path.join("models", "rvm_mobilenetv3_fp32.onnx"),
        "group": "受限 · 需满足条件",
        "adapter": _onnx_factory("rvm"),
        "note": "GPL-3.0：闭源商用分发需合规评估；且为视频逐帧模型，单图批处理非最优。默认禁用。",
    },
    "bgmv2": {
        "name": "PeterL1n · BackgroundMattingV2",
        "license": "MIT",
        "availability": "restricted",
        "model": os.path.join("models", "bgmv2.onnx"),
        "group": "受限 · 需满足条件",
        "adapter": _onnx_factory("bgmv2"),
        "note": "需额外拍摄一张纯背景板做双图输入，不适用于普通单图批处理。默认禁用。",
    },
    "bria_rmbg": {
        "name": "Bria · RMBG-2.0（非商用）",
        "license": "CC BY-NC 4.0",
        "availability": "restricted",
        "model": os.path.join("models", "rmbg-2.0.onnx"),
        "group": "需商业授权 · 默认禁用",
        "adapter": _onnx_factory("birefnet"),
        "note": "权重为 CC BY-NC 4.0，商业使用需向 BRIA 购买授权。默认禁用。",
    },
    "imgly": {
        "name": "imgly · background-removal（AGPL）",
        "license": "AGPL-3.0",
        "availability": "restricted",
        "model": os.path.join("models", "isnet_fp16.onnx"),
        "group": "需商业授权 · 默认禁用",
        "adapter": _onnx_factory("inspyrenet"),
        "note": "AGPL-3.0 且为前端技术栈，闭源商用需购买 IMG.LY 授权。默认禁用。",
    },
}


# 下拉框显示顺序：内置 → 商用友好 → 受限
DISPLAY_ORDER = [
    "hivision", "liying",
    "birefnet", "inspyrenet", "modnet", "pphumanseg", "u2net", "backgroundremover",
    "rvm", "bgmv2", "bria_rmbg", "imgly",
]

# 默认启用（可直接在下拉框选择并处理）的引擎 key
DEFAULT_ENABLED = [k for k in DISPLAY_ORDER
                   if ENGINES[k]["availability"] in ("ready", "needs_model")]


def display_names(include_restricted=True):
    """返回下拉框用的显示名列表。"""
    keys = DISPLAY_ORDER if include_restricted else DEFAULT_ENABLED
    return [ENGINES[k]["name"] for k in keys]


def key_from_display(name):
    """显示名 -> 引擎 key。"""
    for k in DISPLAY_ORDER:
        if ENGINES[k]["name"] == name:
            return k
    return None


def model_path(key, root=None):
    """返回引擎权重文件的绝对路径。root 为资源根目录（兼容 res()）。"""
    rel = ENGINES[key]["model"]
    if root is None:
        return rel
    return os.path.join(root, rel)


def is_model_available(key, root=None):
    path = model_path(key, root)
    return bool(path) and os.path.exists(path)


def status_of(key, root=None):
    """返回 (可否运行, 人类可读原因)。UI 在选择引擎时调用。"""
    e = ENGINES[key]
    if e["availability"] == "restricted":
        return False, e["note"]
    if not is_model_available(key, root):
        return False, ("缺少权重文件：%s\n\n%s" % (e["model"], e["note"]))
    return True, e["note"]


def build_matte(key, root=None):
    """构建指定引擎的 matte 函数：bgr(numpy) -> PIL.RGBA。

    会检查可用性与权重，缺失时抛 FileNotFoundError，许可证受限时抛
    RuntimeError；调用方（UI）应先用 status_of 给出友好提示。
    """
    e = ENGINES.get(key)
    if e is None:
        raise KeyError("未知引擎：%s" % key)
    ok, reason = status_of(key, root)
    if e["availability"] == "restricted":
        raise RuntimeError(reason)
    path = model_path(key, root)
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    return e["adapter"](path)


def describe():
    """返回所有引擎的摘要，便于 --list-engines 自检与文档生成。"""
    lines = []
    for k in DISPLAY_ORDER:
        e = ENGINES[k]
        lines.append("%-18s %-12s %-46s %s" % (
            k, e["license"], e["name"], e["availability"]))
    return "\n".join(lines)


__all__ = [
    "ENGINES", "DISPLAY_ORDER", "DEFAULT_ENABLED",
    "display_names", "key_from_display", "model_path", "is_model_available",
    "status_of", "build_matte", "describe",
]

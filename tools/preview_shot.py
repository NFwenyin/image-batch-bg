"""开发期预览截图工具：载入示例图片、可选处理前几张，并按指定模式截图。

用法： python tools/preview_shot.py <out.png> [mode] [--process 0,2] [--depth 50]
仅在开发环境使用，不会被打包进 EXE。
"""

import importlib
import os
import sys
import time
import tkinter as tk

import cv2
import numpy as np
from PIL import Image, ImageGrab, ImageOps, ImageTk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
doc = importlib.import_module("图片批量换底色")

if len(sys.argv) < 2:
    sys.exit("用法: python tools/preview_shot.py <out.png> [mode] [--process 0,2] [--depth 50]")
OUT = sys.argv[1]
MODE = sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("--") else "compare"
PROCESS = []
if "--process" in sys.argv:
    PROCESS = [int(x) for x in sys.argv[sys.argv.index("--process") + 1].split(",")]
DEPTH = int(sys.argv[sys.argv.index("--depth") + 1]) if "--depth" in sys.argv else 50

CANDIDATES = [
    ("LiYing/images/test1.jpg", "LiYing/images/test2.jpg", "LiYing/images/test3.jpg",
     "HivisionIDPhotos/assets/demoImage.jpg"),
]
SAMPLES = [
    os.path.join(os.path.dirname(ROOT), "上游参考源码", name)
    for name in CANDIDATES[0]
]
# 参考目录可能不存在（例如干净检出），只保留真实存在的样本，避免启动时崩溃。
SAMPLES = [p for p in SAMPLES if os.path.isfile(p)]
if not SAMPLES:
    sys.exit("未找到示例图片：请把上游参考源码目录放在项目同级，或跳过本预览工具。")

root = tk.Tk()
app = doc.App(root)
root.update_idletasks()
root.update()

for path in SAMPLES:
    with Image.open(path) as im:
        pil = ImageOps.exif_transpose(im).convert("RGB")
        dpi = im.info.get("dpi")
    app.items.append({
        "path": path, "original": pil, "result": None, "dpi": dpi,
        "size": pil.size, "name": os.path.basename(path),
        "thumb": doc.make_thumb(pil),
    })

app.index = 0
app.refresh_list()
root.update_idletasks()
root.update()


def composite(path, color=(67, 142, 219)):
    item = next(i for i in app.items if i["path"] == path)
    bgr = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    scale = 760 / max(bgr.shape[:2])
    small = cv2.resize(bgr, (int(bgr.shape[1] * scale), int(bgr.shape[0] * scale)),
                       interpolation=cv2.INTER_AREA)
    rgba = doc.adjust_matte_depth(
        doc.hivision_matting(small, doc.res(os.path.join("models", "hivision_modnet.onnx"))),
        DEPTH)
    bg = Image.new("RGBA", rgba.size, (color[0], color[1], color[2], 255))
    return Image.alpha_composite(bg, rgba).convert("RGB").resize(
        item["size"], Image.Resampling.LANCZOS)


for idx in PROCESS:
    app.items[idx]["result"] = composite(app.items[idx]["path"])
    app._update_row(idx)

app.depth_scale.set(DEPTH)
app.depth_value_var.set(str(DEPTH))
app.view_mode = MODE
app._sync_segment()
app.show_preview()

root.geometry("1280x900+60+40")
root.update_idletasks()
root.lift()
root.attributes("-topmost", True)
root.update_idletasks()
root.update()
time.sleep(1.1)
root.update()

geom = (root.winfo_rootx(), root.winfo_rooty(),
        root.winfo_width(), root.winfo_height())
shot = ImageGrab.grab(bbox=(geom[0], geom[1],
                            geom[0] + geom[2], geom[1] + geom[3]))
shot.save(OUT)
root.attributes("-topmost", False)
print("saved", OUT, shot.size, "| mode", MODE, "| rows", len(app._row_widgets))
root.destroy()

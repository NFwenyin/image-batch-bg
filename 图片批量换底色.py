"""图片批量换底色 v3.1 — 批量抠图换底色工具。

布局：「暗房三栏」——左侧缩略图胶片条 / 中央大图舞台 / 右侧检查器。

功能：
- 批量导入图片，缩略图队列可点选、拖动排序、勾选后批量删除
- HivisionIDPhotos (MODNet) / LiYing (RMBG-1.4) 双抠图引擎
- 可调抠图深度（影响发丝与边缘），默认 50 保持原效果
- 预设色板 + 任意 HEX 自定义底色
- 舞台三态预览：原图 / 效果 / 对比
- 导出保持原文件名、原分辨率、原 DPI；同名文件询问是否覆盖
- 可切换「仅导出已处理项」，避免把未处理的图一起导出
- 默认导出 JPG，可选 PNG

绿色免安装，无需 Python / CUDA 环境。

Design system v3.1「暗房三栏」：浅灰工作台 + 白色工具面板 + 京东红点睛，
所有文字配色经 WCAG AA (≥4.5:1) 校验。
"""

import os
import queue
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk, filedialog, messagebox, colorchooser

import cv2
import numpy as np
from PIL import Image, ImageOps, ImageTk

from engines.hivision_engine import matting_to_rgba as hivision_matting
from engines.liying_engine import LiYingRMBG
from engines.matte_depth import DEFAULT_DEPTH, adjust_matte_depth
from engines.updater import Updater, run_update_bat, compare_versions

APP_TITLE = "图片批量换底色"
APP_VERSION = "3.1.3"
APP_SUBTITLE = "批量抠图 · 换底色 · 导出"
ENGINE_HIVISION = "HivisionIDPhotos · MODNet"
ENGINE_LIYING = "LiYing · RMBG-1.4"

# 底色预设：公安机关证件照常用色（白 / 蓝 / 红 / 深蓝 / 浅灰）+ 海马体风格渐变
# 纯色写法：(name, (r, g, b))；渐变写法：(name, ("G", 顶部 rgb, 底部 rgb))
PRESETS = (
    ("白色", (255, 255, 255)),
    ("蓝色", (67, 142, 219)),
    ("红色", (213, 43, 30)),
    ("深蓝", (0, 51, 153)),
    ("浅灰", (240, 240, 240)),
    ("海马体", ("G", (172, 202, 234), (52, 98, 165))),
)

# --- Design tokens v3.0: light workspace + JD red accent (WCAG AA verified) ---
BRAND = "#E1251B"         # 京东红 4.69:1 on white
BRAND_DEEP = "#C4180F"    # hover / 浅红底上的文字 5.42:1
BRAND_SOFT = "#FDF0EF"    # 浅红底
CANVAS = "#F3F4F6"        # 页面工作台底
SURFACE = "#FFFFFF"       # 面板 / 卡片
SURFACE_ALT = "#F7F8FA"   # 次级浅底
STAGE = "#E9ECF1"         # 舞台（大图衬底）
INK = "#16191F"           # 主文字 17.60:1
INK_2 = "#5B6270"         # 次文字 6.13:1
INK_3 = "#646C79"         # 提示文字 4.99:1
LINE = "#E5E8ED"          # 分隔线
LINE_STRONG = "#D3D8E0"   # 控件描边
SUCCESS = "#12854B"       # 完成态 4.69:1

FONT_BRAND = ("Microsoft YaHei UI", 15, "bold")
FONT_STAGE = ("Microsoft YaHei UI", 12, "bold")
FONT_GROUP = ("Microsoft YaHei UI", 10, "bold")
FONT_UI = ("Microsoft YaHei UI", 10)
FONT_SMALL = ("Microsoft YaHei UI", 9)
FONT_TINY = ("Microsoft YaHei UI", 8)
FONT_BADGE = ("Microsoft YaHei UI", 9, "bold")
FONT_MONO = ("Consolas", 9)
FONT_MONO_MD = ("Consolas", 10)

LEFT_W = 208
RIGHT_W = 300
APPBAR_H = 60
STATUS_H = 30
THUMB_W, THUMB_H = 72, 54


def base_dir():
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def exe_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def res(relative_path):
    return os.path.join(base_dir(), relative_path)


def asset(name):
    """界面图形资产（图标 / 插画）在打包后同样可从内置资源中取到。"""
    return res(os.path.join("assets", name))


def hex_of(rgb):
    return "#%02X%02X%02X" % tuple(rgb)


def parse_hex(value):
    value = value.strip().lstrip("#")
    if len(value) == 6:
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    if len(value) == 3:
        return tuple(int(value[i] * 2, 16) for i in (0, 1, 2))
    raise ValueError("HEX 颜色格式应为 #RRGGBB 或 #RGB")


def is_gradient(spec):
    """判断底色描述是否为渐变（"G", 顶部色, 底部色）。"""
    return isinstance(spec, tuple) and len(spec) == 3 and spec[0] == "G"


def spec_edges(spec):
    """返回 (顶部色, 底部色)；纯色时两者相同。"""
    if is_gradient(spec):
        return tuple(spec[1]), tuple(spec[2])
    return tuple(spec), tuple(spec)


def spec_hex(spec, mid=False):
    """取底色的代表 HEX；渐变默认取顶部色，mid=True 取中间色。"""
    top, bottom = spec_edges(spec)
    if mid:
        return hex_of(tuple((top[i] + bottom[i]) // 2 for i in range(3)))
    return hex_of(top)


def spec_text(spec):
    """状态栏展示用文字：纯色给 HEX，渐变给两端的 HEX。"""
    if is_gradient(spec):
        top, bottom = spec_edges(spec)
        return f"{hex_of(top)} → {hex_of(bottom)} 渐变"
    return hex_of(spec)


def make_background(size, spec):
    """按底色描述生成 RGBA 背景图；渐变沿垂直方向从顶部色过渡到底部色。"""
    top, bottom = spec_edges(spec)
    w, h = size
    if top == bottom:
        return Image.new("RGBA", size, (top[0], top[1], top[2], 255))
    column = Image.new("RGB", (1, h))
    px = column.load()
    for y in range(h):
        t = y / max(1, h - 1)
        px[0, y] = (
            int(round(top[0] + (bottom[0] - top[0]) * t)),
            int(round(top[1] + (bottom[1] - top[1]) * t)),
            int(round(top[2] + (bottom[2] - top[2]) * t)),
        )
    return column.resize((w, h), Image.Resampling.BILINEAR).convert("RGBA")


def dpi_text(dpi):
    if not dpi:
        return "DPI 未标记"
    try:
        return f"{round(float(dpi[0]))} DPI"
    except Exception:
        return "DPI 未标记"


def elide(text, font, max_px):
    """按像素宽度截断文字并补省略号，避免标签把面板撑破。"""
    probe = tkfont.Font(font=font)
    if probe.measure(text) <= max_px:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi) // 2
        if probe.measure(text[:mid] + "…") <= max_px:
            lo = mid + 1
        else:
            hi = mid
    return text[:max(0, lo - 1)] + "…"


def make_thumb(pil, box=(THUMB_W, THUMB_H), bg=(237, 240, 244)):
    """把原图等比装进固定画框，让胶片条里每一格尺寸一致。"""
    canvas = Image.new("RGB", box, bg)
    fitted = ImageOps.contain(pil, box, Image.Resampling.LANCZOS)
    canvas.paste(fitted, ((box[0] - fitted.width) // 2,
                          (box[1] - fitted.height) // 2))
    return ImageTk.PhotoImage(canvas)


def draw_check(canvas, x, y, size=14, fill=BRAND):
    """绘制勾选角标：红色圆角底 + 白色对勾。"""
    canvas.delete("check")
    canvas.create_oval(x, y, x + size, y + size, fill=fill, outline=fill,
                       tags="check")
    w = size
    canvas.create_line(x + w * 0.27, y + w * 0.52,
                       x + w * 0.44, y + w * 0.69,
                       x + w * 0.74, y + w * 0.33,
                       fill="#FFFFFF", width=2, capstyle="round",
                       joinstyle="round", tags="check")


def round_rect(canvas, x, y, w, h, r, fill, outline=None):
    """Draw a rounded rectangle on a Canvas (pixel-precise badge/logo shape)."""
    points = [
        x + r, y, x + w - r, y, x + w, y, x + w, y + r,
        x + w, y + h - r, x + w, y + h, x + w - r, y + h,
        x + r, y + h, x, y + h, x, y + h - r,
        x, y, x, y, x, y + r,
    ]
    return canvas.create_polygon(
        points, smooth=True, splinesteps=12,
        fill=fill, outline=outline or fill)


def pill(canvas, x, y, w, h, fill):
    """胶囊形徽章：两个半圆 + 中间矩形，避免平滑多边形在左边留下的缺口。"""
    r = h / 2.0
    ids = (
        canvas.create_oval(x, y, x + h, y + h, fill=fill, outline=fill),
        canvas.create_oval(x + w - h, y, x + w, y + h, fill=fill, outline=fill),
        canvas.create_rectangle(x + r, y, x + w - r, y + h, fill=fill, outline=fill),
    )
    return ids


class DepthSlider(tk.Canvas):
    """自绘滑杆：轨道 + 品牌色进度 + 白芯红环手柄，比 ttk.Scale 在浅色主题下更可控。"""

    def __init__(self, parent, value=DEFAULT_DEPTH, command=None, **kwargs):
        super().__init__(parent, height=24, bg=SURFACE, highlightthickness=0,
                         bd=0, cursor="hand2", **kwargs)
        self._value = float(value)
        self._command = command
        self.bind("<Configure>", lambda _e: self._redraw())
        self.bind("<Button-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)

    def get(self):
        return int(round(self._value))

    def set(self, value):
        self._value = max(0.0, min(100.0, float(value)))
        self._redraw()

    def _geometry(self):
        width = max(1, self.winfo_width())
        pad = 9
        pos = pad + (width - 2 * pad) * self._value / 100.0
        return width, pad, pos

    def _redraw(self):
        self.delete("all")
        width, pad, pos = self._geometry()
        if width <= 2 * pad:
            return
        cy = 12
        self.create_line(pad, cy, width - pad, cy, fill=LINE, width=6,
                         capstyle="round")
        if pos > pad:
            self.create_line(pad, cy, pos, cy, fill=BRAND, width=6,
                             capstyle="round")
        self.create_oval(pos - 8, cy - 8, pos + 8, cy + 8, fill=SURFACE,
                         outline=BRAND, width=2)
        self.create_oval(pos - 3, cy - 3, pos + 3, cy + 3, fill=BRAND,
                         outline=BRAND)

    def _apply(self, x):
        width, pad, _ = self._geometry()
        ratio = (x - pad) / max(1.0, width - 2 * pad)
        self._value = max(0.0, min(100.0, ratio * 100))
        self._redraw()
        if self._command:
            self._command()

    def _on_press(self, event):
        self._apply(event.x)

    def _on_drag(self, event):
        self._apply(event.x)


class App:
    def __init__(self, root):
        self.root = root
        self.root.title(f"{APP_TITLE}  v{APP_VERSION}")
        self.root.geometry("1280x900+60+40")
        self.root.minsize(1180, 840)
        self.root.configure(bg=CANVAS)

        self.items = []
        self.index = 0
        self.processing = False
        self.polling = False
        self.msg_queue = queue.Queue()
        self.view_mode = "orig"          # orig | result | compare
        self._stage_photos = []
        self._empty_photo = None
        self._row_widgets = []
        self._stage_job = None
        self._last_box = (0, 0)

        # 胶片条：勾选集合与拖拽状态（与“当前预览项”index 相互独立）
        self.checked = set()
        self._drag = None                # 拖拽进行中的上下文
        self._drag_hint = None
        self.only_processed = tk.BooleanVar(value=False)

        self.export_dir = os.path.join(exe_dir(), "导出")
        self.preset_index = 1  # 默认蓝色

        self._apply_window_icon()
        self._setup_style()
        self._build_ui()
        self._bind_shortcuts()
        self.show_preview()

    # ---------- 图形资产 ----------
    def _load_image(self, name, size=None):
        """读取内置图片，返回 Tk 可用的 PhotoImage；缺失时返回 None 而不是崩溃。"""
        path = asset(name)
        if not os.path.exists(path):
            return None
        try:
            with Image.open(path) as im:
                img = im.convert("RGBA")
                if size:
                    img = img.resize(size, Image.Resampling.LANCZOS)
        except Exception:
            return None
        return ImageTk.PhotoImage(img)

    def _apply_window_icon(self):
        """标题栏 / 任务栏 / EXE 图标：Windows 走 ICO，其余平台用 PNG。"""
        ico = asset("app_icon.ico")
        try:
            if sys.platform == "win32" and os.path.exists(ico):
                self.root.iconbitmap(default=ico)
        except Exception:
            pass
        photo = self._load_image("app_icon.png")
        if photo is not None:
            try:
                self.root.iconphoto(True, photo)
                self._win_icon = photo  # 保持引用，避免被回收
            except Exception:
                pass

    def _setup_style(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".",
                        background=SURFACE, foreground=INK,
                        fieldbackground=SURFACE, bordercolor=LINE_STRONG,
                        font=FONT_UI, insertcolor=INK)
        style.configure("TFrame", background=SURFACE)
        style.configure("TLabel", background=SURFACE, foreground=INK, font=FONT_UI)
        style.configure("TButton",
                        background=SURFACE, foreground=INK,
                        borderwidth=1, bordercolor=LINE_STRONG,
                        focuscolor=BRAND, padding=(8, 6))
        style.map("TButton",
                  background=[("active", SURFACE_ALT), ("disabled", CANVAS)],
                  foreground=[("disabled", INK_3)])
        style.configure("Primary.TButton",
                        background=BRAND, foreground="#FFFFFF",
                        borderwidth=0, font=FONT_GROUP, padding=(8, 12))
        style.map("Primary.TButton",
                  background=[("active", BRAND_DEEP), ("disabled", LINE_STRONG)],
                  foreground=[("disabled", "#FFFFFF")])
        style.configure("Secondary.TButton",
                        background=SURFACE, foreground=INK,
                        borderwidth=1, bordercolor=LINE_STRONG,
                        font=FONT_GROUP, padding=(8, 10))
        style.map("Secondary.TButton",
                  background=[("active", SURFACE_ALT), ("disabled", CANVAS)],
                  foreground=[("disabled", INK_3)])
        style.configure("TCombobox",
                        fieldbackground=SURFACE, background=SURFACE,
                        foreground=INK, arrowcolor=BRAND,
                        bordercolor=LINE_STRONG, padding=5)
        style.map("TCombobox",
                  fieldbackground=[("readonly", SURFACE)],
                  foreground=[("readonly", INK)],
                  background=[("readonly", SURFACE)])
        style.configure("TEntry",
                        fieldbackground=SURFACE, foreground=INK,
                        bordercolor=LINE_STRONG, padding=5)
        style.configure("TScale", background=BRAND, troughcolor=CANVAS,
                        bordercolor=CANVAS, lightcolor=BRAND, darkcolor=BRAND)
        style.configure("Horizontal.TProgressbar",
                        troughcolor="#E7EAEF", background=BRAND, bordercolor="#E7EAEF")
        style.configure("Vertical.TScrollbar", background=CANVAS,
                        troughcolor=CANVAS, bordercolor=CANVAS, arrowcolor=INK_2,
                        width=10)

    # ---------- 布局骨架 ----------
    def _build_ui(self):
        self._build_appbar()

        self._build_statusbar()

        main = tk.Frame(self.root, bg=CANVAS)
        main.pack(fill="both", expand=True, padx=12, pady=12)

        left = tk.Frame(main, bg=CANVAS, width=LEFT_W)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)

        right = tk.Frame(main, bg=CANVAS, width=RIGHT_W)
        right.pack(side="right", fill="y")
        right.pack_propagate(False)

        center = tk.Frame(main, bg=CANVAS)
        center.pack(side="left", fill="both", expand=True, padx=12)

        self._build_filmstrip(left)
        self._build_stage(center)
        self._build_inspector(right)

    def _build_appbar(self):
        bar = tk.Frame(self.root, bg=SURFACE, height=APPBAR_H)
        bar.pack(fill="x", side="top")
        tk.Frame(bar, bg=LINE, height=1).pack(side="bottom", fill="x")

        self._logo_photo = self._load_image("app_icon.png", (34, 34))
        if self._logo_photo is not None:
            logo = tk.Label(bar, bg=SURFACE, bd=0, image=self._logo_photo)
        else:
            logo = tk.Label(bar, bg=SURFACE, bd=0, text="图", fg=BRAND,
                            font=("Microsoft YaHei UI", 15, "bold"))
        logo.pack(side="left", padx=(16, 10), pady=11)

        brand = tk.Frame(bar, bg=SURFACE)
        brand.pack(side="left", fill="y", pady=9)
        row = tk.Frame(brand, bg=SURFACE)
        row.pack(anchor="w")
        tk.Label(row, text=APP_TITLE, bg=SURFACE, fg=INK,
                 font=FONT_BRAND).pack(side="left")
        badge = tk.Canvas(row, width=46, height=19, bg=SURFACE,
                          highlightthickness=0)
        badge.pack(side="left", padx=(9, 0), pady=(4, 0))
        pill(badge, 0, 1, 46, 17, BRAND_SOFT)
        badge.create_text(23, 9, text=f"v{APP_VERSION}", fill=BRAND_DEEP,
                          font=FONT_BADGE)
        tk.Label(brand, text=APP_SUBTITLE, bg=SURFACE, fg=INK_2,
                 font=FONT_SMALL).pack(anchor="w", pady=(2, 0))

        # 右侧：更新 + 授权说明 + 快捷键提示
        tk.Button(bar, text="检查更新", command=self.check_update,
                  bg=SURFACE, fg=INK_2, font=FONT_UI,
                  activebackground=BRAND_SOFT, activeforeground=BRAND_DEEP,
                  relief="flat", bd=0, padx=12, pady=6,
                  cursor="hand2").pack(side="right", padx=(0, 6))
        tk.Button(bar, text="授权说明", command=self.show_license,
                  bg=SURFACE, fg=INK_2, font=FONT_UI,
                  activebackground=BRAND_SOFT, activeforeground=BRAND_DEEP,
                  relief="flat", bd=0, padx=12, pady=6,
                  cursor="hand2").pack(side="right", padx=(0, 14))
        tk.Frame(bar, bg=LINE, width=1, height=18).pack(side="right", padx=(0, 6))
        tk.Label(bar, text="← → 翻页 · Ctrl+O 导入 · Ctrl+E 导出",
                 bg=SURFACE, fg=INK_3, font=FONT_SMALL).pack(side="right", padx=(0, 12))

    def _build_statusbar(self):
        bar = tk.Frame(self.root, bg=SURFACE, height=STATUS_H)
        bar.pack(fill="x", side="bottom")
        tk.Frame(bar, bg=LINE, height=1).pack(side="top", fill="x")

        self.status_var = tk.StringVar(value="就绪 · 批量导入图片后点「开始换底色」")
        tk.Label(bar, textvariable=self.status_var, bg=SURFACE, fg=INK_2,
                 font=FONT_SMALL, anchor="w").pack(
            side="left", padx=16, fill="x", expand=True)

        self.pct_var = tk.StringVar(value="0%")
        tk.Label(bar, textvariable=self.pct_var, bg=SURFACE, fg=BRAND_DEEP,
                 font=FONT_MONO, width=4, anchor="e").pack(side="right", padx=(0, 14))
        self.progress = ttk.Progressbar(bar, mode="determinate", maximum=100,
                                        length=180)
        self.progress.pack(side="right", padx=(0, 8), pady=8)

    # ---------- 左：胶片条 ----------
    def _build_filmstrip(self, parent):
        card = tk.Frame(parent, bg=SURFACE, highlightthickness=1,
                        highlightbackground=LINE)
        card.pack(fill="both", expand=True)

        head = tk.Frame(card, bg=SURFACE)
        head.pack(fill="x")
        tk.Label(head, text="队列", bg=SURFACE, fg=INK,
                 font=FONT_GROUP).pack(side="left", padx=(12, 6), pady=(12, 10))
        self.queue_count = tk.StringVar(value="0")
        chip = tk.Canvas(head, width=30, height=17, bg=SURFACE,
                         highlightthickness=0)
        chip.pack(side="left", pady=(13, 0))
        self.queue_chip = chip
        rect = pill(chip, 0, 0, 30, 17, BRAND)
        self.queue_chip_text = chip.create_text(15, 9, text="0", fill="#FFFFFF",
                                                font=FONT_TINY)
        for item_id in rect:
            chip.tag_lower(item_id)

        tk.Button(head, text="导入", command=self.import_images,
                  bg=BRAND_SOFT, fg=BRAND_DEEP, font=FONT_SMALL,
                  activebackground="#FBE3E1", activeforeground=BRAND_DEEP,
                  relief="flat", bd=0, padx=10, pady=3,
                  cursor="hand2").pack(side="right", padx=(0, 10), pady=(11, 9))

        # 全选：用一个可点击的小方块，与行内的勾选角标同一视觉语言
        self.select_all_btn = tk.Canvas(head, width=17, height=17, bg=SURFACE,
                                        highlightthickness=0, cursor="hand2")
        self.select_all_btn.pack(side="right", padx=(0, 8), pady=(13, 0))
        self.select_all_btn.bind("<Button-1>", lambda _e: self.toggle_select_all())
        self._paint_select_all()

        tk.Frame(card, bg=LINE, height=1).pack(fill="x")

        body = tk.Frame(card, bg=SURFACE)
        body.pack(fill="both", expand=True)

        canvas = tk.Canvas(body, bg=SURFACE, highlightthickness=0, bd=0)
        scroll = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        self.film_canvas = canvas
        self.film_scroll = scroll
        self._scroll_shown = True
        self.film_inner = tk.Frame(canvas, bg=SURFACE)
        self.film_window = canvas.create_window((0, 0), window=self.film_inner,
                                                anchor="nw")
        self.film_inner.bind("<Configure>", self._on_film_configure)
        canvas.bind("<Configure>", self._on_canvas_configure)
        canvas.configure(scrollregion=(0, 0, 0, 0))

        self._film_empty = tk.Label(
            self.film_inner, text="还没有图片\n点上方「导入」添加",
            bg=SURFACE, fg=INK_3, font=FONT_SMALL, justify="center")
        self._film_empty.pack(pady=28)

        # 底部：默认是「清空队列」，有勾选时切换成批量删除工具条
        foot = tk.Frame(card, bg=SURFACE)
        foot.pack(fill="x")
        tk.Frame(foot, bg=LINE, height=1).pack(fill="x")
        self.film_foot = foot

        self.foot_default = tk.Frame(foot, bg=SURFACE)
        tk.Button(self.foot_default, text="清空队列", command=self.clear_all,
                  bg=SURFACE, fg=INK_2, font=FONT_SMALL,
                  activebackground=SURFACE_ALT, activeforeground=INK,
                  relief="flat", bd=0, pady=7, cursor="hand2").pack(fill="x")

        self.foot_bulk = tk.Frame(foot, bg=SURFACE)
        self.bulk_label = tk.StringVar(value="已选 0 项")
        tk.Label(self.foot_bulk, textvariable=self.bulk_label, bg=SURFACE,
                 fg=INK_2, font=FONT_SMALL).pack(side="left", padx=(12, 0))
        self.delete_btn = tk.Button(
            self.foot_bulk, text="删除", command=self.delete_checked,
            bg=BRAND, fg="#FFFFFF", font=FONT_BADGE,
            activebackground=BRAND_DEEP, activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=12, pady=4, cursor="hand2")
        self.delete_btn.pack(side="right", padx=(0, 10), pady=5)
        tk.Button(self.foot_bulk, text="取消", command=self.clear_checked,
                  bg=SURFACE, fg=INK_2, font=FONT_SMALL,
                  activebackground=SURFACE_ALT, activeforeground=INK,
                  relief="flat", bd=0, padx=8, cursor="hand2").pack(
            side="right", pady=5)

        self.foot_default.pack(fill="x")

    def _paint_select_all(self):
        canvas = self.select_all_btn
        canvas.delete("all")
        total = len(self.items)
        checked = len([i for i in self.checked if i < total])
        if total and checked == total:
            canvas.create_rectangle(0, 0, 17, 17, fill=BRAND, outline=BRAND)
            canvas.create_line(4, 9, 7.5, 12.5, 13, 5, fill="#FFFFFF",
                               width=2, capstyle="round", joinstyle="round")
        elif checked:
            canvas.create_rectangle(0, 0, 17, 17, fill=SURFACE,
                                    outline=BRAND, width=1)
            canvas.create_line(4, 9, 7.5, 12.5, 13, 5, fill=BRAND,
                               width=2, capstyle="round", joinstyle="round")
        else:
            canvas.create_rectangle(0, 0, 17, 17, fill=SURFACE,
                                    outline=LINE_STRONG, width=1)

    def _sync_bulk_bar(self):
        self.bulk_label.set(f"已选 {len(self.checked)} 项")
        if self.checked:
            self.foot_default.pack_forget()
            self.foot_bulk.pack(fill="x")
        else:
            self.foot_bulk.pack_forget()
            self.foot_default.pack(fill="x")
        self._paint_select_all()

    def _film_row(self, i, item):
        selected = (i == self.index)
        bg = BRAND_SOFT if selected else SURFACE
        done = item.get("result") is not None
        is_checked = i in self.checked

        row = tk.Frame(self.film_inner, bg=bg, cursor="hand2")
        row.pack(fill="x")

        bar = tk.Frame(row, bg=BRAND if selected else bg, width=3, cursor="hand2")
        bar.pack(side="left", fill="y")

        holder = tk.Frame(row, bg=LINE_STRONG, width=THUMB_W, height=THUMB_H,
                          cursor="hand2")
        holder.pack(side="left", padx=(7, 8), pady=6)
        holder.pack_propagate(False)
        thumb = item.get("thumb")
        pic = tk.Label(holder, bg=bg, bd=0, cursor="hand2")
        if thumb is not None:
            pic.configure(image=thumb)
        pic.pack(fill="both", expand=True)

        # 勾选角标：叠在缩略图右上角，未勾选时显示空心圈
        badge = tk.Canvas(row, width=16, height=16, bg=bg,
                          highlightthickness=0, cursor="hand2")
        badge.place(in_=holder, relx=1.0, rely=0.0, x=-13, y=-6)
        if is_checked:
            draw_check(badge, 0, 0, 15, BRAND)
        else:
            badge.create_oval(1, 1, 14, 14, fill=SURFACE, outline=LINE_STRONG)
        badge.bind("<Button-1>", lambda _e, k=i: self.toggle_check(k))

        txt = tk.Frame(row, bg=bg, cursor="hand2")
        txt.pack(side="left", fill="both", expand=True, padx=(0, 6), pady=(7, 6))
        label = f"{i + 1:02d}  {item['name']}"
        name = tk.Label(txt, text=elide(label, FONT_SMALL, 92),
                        bg=bg, fg=INK, font=FONT_SMALL, anchor="w", cursor="hand2")
        name.pack(fill="x")

        sub = tk.Frame(txt, bg=bg, cursor="hand2")
        sub.pack(fill="x", pady=(4, 0))
        dot = tk.Frame(sub, bg=SUCCESS if done else LINE_STRONG,
                       width=6, height=6)
        dot.pack(side="left", pady=2)
        status = tk.Label(sub, text="已处理" if done else "待处理",
                          bg=bg, fg=SUCCESS if done else INK_3,
                          font=FONT_TINY, cursor="hand2")
        status.pack(side="left", padx=(5, 0))

        widgets = {"row": row, "bar": bar, "holder": holder, "dot": dot,
                   "status": status, "name": name, "badge": badge, "bg": bg,
                   "txt": txt}
        self._bind_click(row, i)
        self._bind_wheel(row)
        return widgets

    def _bind_click(self, widget, i):
        widget.bind("<Button-1>", lambda e, k=i: self._on_row_press(e, k))
        widget.bind("<B1-Motion>", lambda e, k=i: self._on_row_motion(e, k))
        widget.bind("<ButtonRelease-1>", lambda _e: self._on_row_release())
        widget.bind("<MouseWheel>", self._on_wheel)
        for child in widget.winfo_children():
            self._bind_click(child, i)

    def _bind_wheel(self, widget):
        widget.bind("<MouseWheel>", self._on_wheel)
        for child in widget.winfo_children():
            self._bind_wheel(child)

    # ---------- 拖动排序 ----------
    def _on_row_press(self, event, i):
        self._drag = {"index": i, "y0": event.y_root, "active": False,
                      "target": i}
        self.select_image(i)

    def _on_row_motion(self, event, i):
        drag = self._drag
        if drag is None or drag["index"] != i:
            return
        # 超过 5px 才认定是拖动，避免单击被误判
        if not drag["active"]:
            if abs(event.y_root - drag["y0"]) < 5:
                return
            drag["active"] = True
            widgets = self._row_widgets[i]
            widgets["row"].configure(cursor="fleur")
            self._show_drag_ghost(i, widgets)
        target = self._drop_target(event.y_root)
        drag["target"] = target
        self._show_drop_hint(target)
        self._move_ghost(event.y_root)
        # 靠近上下边缘时自动滚动
        canvas_y = event.y_root - self.film_canvas.winfo_rooty()
        height = self.film_canvas.winfo_height()
        if canvas_y < 28:
            self.film_canvas.yview_scroll(-1, "units")
        elif canvas_y > height - 28:
            self.film_canvas.yview_scroll(1, "units")

    def _show_drag_ghost(self, i, widgets):
        """拖动时跟随鼠标的半透明行缩略（用 Toplevel 承载，避免重排抖动）。"""
        self._hide_ghost()
        item = self.items[i]
        ghost = tk.Toplevel(self.root)
        ghost.overrideredirect(True)
        ghost.attributes("-topmost", True)
        try:
            ghost.attributes("-alpha", 0.88)
        except Exception:
            pass
        frame = tk.Frame(ghost, bg=SURFACE, highlightthickness=1,
                         highlightbackground=BRAND)
        frame.pack()
        thumb = item.get("thumb")
        if thumb is not None:
            tk.Label(frame, image=thumb, bg=SURFACE, bd=0).pack(
                side="left", padx=6, pady=6)
            ghost.image = thumb
        tk.Label(frame, text=elide(f"{i + 1:02d}  {item['name']}",
                                   FONT_SMALL, 110),
                 bg=SURFACE, fg=INK, font=FONT_SMALL).pack(
            side="left", padx=(0, 12), pady=6)
        self._drag["ghost"] = ghost
        self._drag["ghost_offset"] = 8

    def _move_ghost(self, y_root):
        ghost = self._drag.get("ghost") if self._drag else None
        if ghost is None:
            return
        x = self.film_canvas.winfo_rootx() + 12
        ghost.geometry(f"+{x}+{int(y_root) - 14}")

    def _hide_ghost(self):
        if self._drag and self._drag.get("ghost") is not None:
            try:
                self._drag["ghost"].destroy()
            except Exception:
                pass
            self._drag["ghost"] = None

    def _drop_target(self, y_root):
        """返回插入位置（0..len(items)），以行中线为界。"""
        for k, widgets in enumerate(self._row_widgets):
            row = widgets["row"]
            top = row.winfo_rooty()
            mid = top + row.winfo_height() / 2
            if y_root < mid:
                return k
        return len(self._row_widgets)

    def _show_drop_hint(self, target):
        if self._drag_hint is not None:
            try:
                self._drag_hint.destroy()
            except Exception:
                pass
            self._drag_hint = None
        hint = tk.Frame(self.film_inner, bg=BRAND, height=2)
        if target >= len(self._row_widgets):
            hint.place(in_=self.film_inner, relx=0, rely=1.0, anchor="sw",
                       relwidth=1.0, y=-1)
        else:
            row = self._row_widgets[target]["row"]
            hint.place(in_=row, relx=0, rely=0.0, anchor="nw", relwidth=1.0)
        hint.lift()
        self._drag_hint = hint

    def _on_row_release(self, _event=None):
        drag = self._drag
        self._drag = None
        if drag is None:
            return
        self._hide_ghost_for(drag)
        if self._drag_hint is not None:
            try:
                self._drag_hint.destroy()
            except Exception:
                pass
            self._drag_hint = None
        for widgets in self._row_widgets:
            widgets["row"].configure(cursor="hand2")
        if not drag["active"]:
            return
        src = drag["index"]
        dst = drag["target"]
        if dst > src:
            dst -= 1
        if dst == src:
            return
        self.move_item(src, dst)

    @staticmethod
    def _hide_ghost_for(drag):
        ghost = drag.get("ghost") if drag else None
        if ghost is not None:
            try:
                ghost.destroy()
            except Exception:
                pass
            drag["ghost"] = None

    def _rebuild_order(self):
        """只重排胶片条子控件，避免整表重建导致的闪烁。"""
        for widgets in self._row_widgets:
            widgets["row"].pack_forget()
        for widgets in self._row_widgets:
            widgets["row"].pack(fill="x")

    def move_item(self, src, dst):
        if not (0 <= src < len(self.items)):
            return
        item = self.items.pop(src)
        self.items.insert(dst, item)
        # 勾选集合与当前预览项跟随移动
        self.checked = {self._remap(k, src, dst) for k in self.checked}
        if self.index == src:
            self.index = dst
        else:
            self.index = self._remap(self.index, src, dst)
        self._rebuild_order()
        self._relabel_rows()
        self._set_selected()
        self._scroll_to(dst)
        self.status_var.set(
            f"已移动「{item['name']}」到第 {dst + 1} 位")

    @staticmethod
    def _remap(k, src, dst):
        """把旧下标按“取出 src 再插到 dst”的规则映射到新下标。"""
        if k == src:
            return dst
        if src < k <= dst:
            return k - 1
        if dst <= k < src:
            return k + 1
        return k

    def _relabel_rows(self):
        for i, widgets in enumerate(self._row_widgets):
            if i >= len(self.items):
                break
            widgets["name"].configure(
                text=elide(f"{i + 1:02d}  {self.items[i]['name']}",
                           FONT_SMALL, 92))

    # ---------- 勾选与批量删除 ----------
    def toggle_check(self, i):
        if i in self.checked:
            self.checked.discard(i)
        else:
            self.checked.add(i)
        self._refresh_badges()
        self._sync_bulk_bar()

    def toggle_select_all(self):
        if not self.items:
            return
        if len(self.checked) >= len(self.items):
            self.checked.clear()
        else:
            self.checked = set(range(len(self.items)))
        self._refresh_badges()
        self._sync_bulk_bar()

    def clear_checked(self):
        self.checked.clear()
        self._refresh_badges()
        self._sync_bulk_bar()

    def _refresh_badges(self):
        for i, widgets in enumerate(self._row_widgets):
            badge = widgets["badge"]
            badge.delete("all")
            if i in self.checked:
                draw_check(badge, 0, 0, 15, BRAND)
            else:
                badge.create_oval(1, 1, 14, 14, fill=SURFACE,
                                  outline=LINE_STRONG)

    def delete_checked(self):
        if not self.checked:
            return
        if self.processing:
            messagebox.showinfo("提示", "正在处理中，请稍后再删除")
            return
        targets = sorted(self.checked)
        names = [self.items[i]["name"] for i in targets if i < len(self.items)]
        preview = "\n".join(names[:5])
        if len(names) > 5:
            preview += f"\n… 等共 {len(names)} 张"
        if not messagebox.askyesno(
                "删除图片",
                f"确定从队列中删除以下 {len(names)} 张图片？\n\n{preview}\n\n"
                "只从队列移除，不会删除磁盘上的原文件。",
                icon="warning"):
            return

        current = self.items[self.index] if self.items else None
        keep = [item for k, item in enumerate(self.items) if k not in self.checked]
        removed = len(self.items) - len(keep)
        self.items = keep
        self.checked.clear()
        if not self.items:
            self.index = 0
        elif current in self.items:
            self.index = self.items.index(current)
        else:
            self.index = min(targets[0], len(self.items) - 1)

        self.refresh_list()
        self._scroll_to(self.index)
        self._sync_export_hint()
        self.status_var.set(
            f"已从队列移除 {removed} 张（原文件仍保留在磁盘）")

    def _on_wheel(self, event):
        self.film_canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def _on_film_configure(self, _event=None):
        self.film_canvas.configure(scrollregion=self.film_canvas.bbox("all"))
        self._sync_film_scroll()

    def _on_canvas_configure(self, event):
        self.film_canvas.itemconfigure(self.film_window, width=event.width)
        self._sync_film_scroll()

    def _sync_film_scroll(self):
        """队列内容装得下时隐藏滚动条，避免空轨道占位。"""
        need = self.film_inner.winfo_reqheight() > self.film_canvas.winfo_height() + 2
        if need == self._scroll_shown:
            return
        if need:
            self.film_scroll.pack(side="right", fill="y", before=self.film_canvas)
        else:
            self.film_scroll.pack_forget()
        self._scroll_shown = need

    # ---------- 中：舞台 ----------
    def _build_stage(self, parent):
        card = tk.Frame(parent, bg=SURFACE, highlightthickness=1,
                        highlightbackground=LINE)
        card.pack(fill="both", expand=True)

        toolbar = tk.Frame(card, bg=SURFACE, height=56)
        toolbar.pack(fill="x")
        toolbar.pack_propagate(False)

        info = tk.Frame(toolbar, bg=SURFACE)
        info.pack(side="left", fill="x", expand=True, padx=(16, 10), pady=8)
        self.stage_title = tk.Label(info, text="未选择图片", bg=SURFACE, fg=INK,
                                    font=FONT_STAGE, anchor="w")
        self.stage_title.pack(fill="x")
        self.stage_meta = tk.Label(info, text="导入图片后可在此预览",
                                   bg=SURFACE, fg=INK_3, font=FONT_SMALL,
                                   anchor="w")
        self.stage_meta.pack(fill="x", pady=(2, 0))

        nav = tk.Frame(toolbar, bg=SURFACE)
        nav.pack(side="right", padx=(0, 14))
        self._seg = tk.Frame(nav, bg=SURFACE, highlightthickness=1,
                             highlightbackground=LINE_STRONG)
        self._seg.pack(side="left", padx=(0, 14))
        self._seg_labels = {}
        for key, label in (("orig", "原图"), ("result", "效果"), ("compare", "对比")):
            lb = tk.Label(self._seg, text=label, font=FONT_SMALL, padx=13, pady=4,
                          cursor="hand2")
            lb.pack(side="left")
            lb.bind("<Button-1>", lambda _e, k=key: self.set_view_mode(k))
            self._seg_labels[key] = lb

        prev_btn = tk.Label(nav, text="‹", bg=SURFACE, fg=INK_2,
                            font=("Consolas", 15), padx=8, cursor="hand2")
        prev_btn.pack(side="left")
        prev_btn.bind("<Button-1>", lambda _e: self.prev_image())
        prev_btn.bind("<Enter>", lambda _e: prev_btn.configure(fg=BRAND))
        prev_btn.bind("<Leave>", lambda _e: prev_btn.configure(fg=INK_2))

        self.page_var = tk.StringVar(value="0 / 0")
        tk.Label(nav, textvariable=self.page_var, bg=SURFACE, fg=INK,
                 font=FONT_MONO_MD, width=6, anchor="center").pack(side="left")

        next_btn = tk.Label(nav, text="›", bg=SURFACE, fg=INK_2,
                            font=("Consolas", 15), padx=8, cursor="hand2")
        next_btn.pack(side="left")
        next_btn.bind("<Button-1>", lambda _e: self.next_image())
        next_btn.bind("<Enter>", lambda _e: next_btn.configure(fg=BRAND))
        next_btn.bind("<Leave>", lambda _e: next_btn.configure(fg=INK_2))

        tk.Frame(card, bg=LINE, height=1).pack(fill="x")

        holder = tk.Frame(card, bg=STAGE)
        holder.pack(fill="both", expand=True)
        holder.bind("<Configure>", self._on_stage_resize)
        self.stage_holder = holder

        # 单图
        self.single_box = tk.Frame(holder, bg=STAGE)
        self.single_label = tk.Label(self.single_box, bg=STAGE, bd=0)
        self.single_label.pack(expand=True)

        # 对比（并排双联）
        self.compare_box = tk.Frame(holder, bg=STAGE)
        self.compare_box.columnconfigure(0, weight=1)
        self.compare_box.columnconfigure(2, weight=1)
        self.compare_box.rowconfigure(1, weight=1)

        tk.Label(self.compare_box, text="原图", bg=STAGE, fg=INK_3,
                 font=FONT_TINY).grid(row=0, column=0, sticky="w",
                                      padx=(14, 0), pady=(10, 0))
        tk.Label(self.compare_box, text="换底色后", bg=STAGE, fg=BRAND_DEEP,
                 font=FONT_TINY).grid(row=0, column=2, sticky="w",
                                      padx=(14, 0), pady=(10, 0))
        tk.Frame(self.compare_box, bg=LINE_STRONG, width=1).grid(
            row=0, column=1, rowspan=2, sticky="ns", pady=12)

        self.cmp_a = tk.Label(self.compare_box, bg=STAGE, bd=0)
        self.cmp_a.grid(row=1, column=0, sticky="nsew", padx=(10, 2), pady=(2, 10))
        self.cmp_b = tk.Label(self.compare_box, bg=STAGE, bd=0)
        self.cmp_b.grid(row=1, column=2, sticky="nsew", padx=(2, 10), pady=(2, 10))

        # 空状态
        self.empty_box = tk.Frame(holder, bg=STAGE)
        inner = tk.Frame(self.empty_box, bg=STAGE)
        inner.place(relx=0.5, rely=0.5, anchor="center")
        if self._empty_photo is None:
            self._empty_photo = self._load_image("empty_state.png", (320, 178))
        if self._empty_photo is not None:
            tk.Label(inner, image=self._empty_photo, bg=STAGE, bd=0).pack(
                pady=(0, 12))
        self.empty_title = tk.StringVar(value="尚未导入图片")
        self.empty_hint = tk.StringVar(value="点左上角「导入」选择图片")
        tk.Label(inner, textvariable=self.empty_title, bg=STAGE, fg=INK_2,
                 font=FONT_UI).pack()
        tk.Label(inner, textvariable=self.empty_hint, bg=STAGE, fg=INK_3,
                 font=FONT_SMALL).pack(pady=(5, 0))
        self._stage_inner = inner

        self._stage_show("empty")
        self._sync_segment()

    def _on_stage_resize(self, event):
        if abs(event.width - self._last_box[0]) < 6 and \
                abs(event.height - self._last_box[1]) < 6:
            return
        self._last_box = (event.width, event.height)
        if self._stage_job is not None:
            try:
                self.root.after_cancel(self._stage_job)
            except Exception:
                pass
        self._stage_job = self.root.after(90, self._render_stage)

    def _stage_show(self, which):
        for box in (self.single_box, self.compare_box, self.empty_box):
            box.pack_forget()
        target = {"single": self.single_box,
                  "compare": self.compare_box,
                  "empty": self.empty_box}[which]
        target.pack(fill="both", expand=True)

    def _stage_size(self):
        w = self.stage_holder.winfo_width()
        h = self.stage_holder.winfo_height()
        if w < 80:
            w = 620
        if h < 80:
            h = 520
        return max(120, w - 48), max(120, h - 40)

    def _sync_segment(self):
        for key, lb in self._seg_labels.items():
            if key == self.view_mode:
                lb.configure(bg=BRAND, fg="#FFFFFF")
            else:
                lb.configure(bg=SURFACE, fg=INK_2)

    def set_view_mode(self, key):
        if key == self.view_mode:
            return
        self.view_mode = key
        self._sync_segment()
        self._render_stage()

    # ---------- 右：检查器 ----------
    def _build_inspector(self, parent):
        actions = tk.Frame(parent, bg=CANVAS)
        actions.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Button(actions, text="开始换底色", style="Primary.TButton",
                   command=self.start_process).pack(fill="x")
        self.export_button = ttk.Button(actions, text="导出全部",
                                       style="Secondary.TButton",
                                       command=self.export_results)
        self.export_button.pack(fill="x", pady=(8, 0))

        box = tk.Frame(parent, bg=CANVAS)
        box.pack(side="top", fill="both", expand=True)

        # 1. 抠图
        g1 = self._section(box, "抠图")
        tk.Label(g1, text="引擎", bg=SURFACE, fg=INK_3,
                 font=FONT_SMALL).pack(anchor="w")
        self.engine_combo = ttk.Combobox(
            g1, values=(ENGINE_HIVISION, ENGINE_LIYING), state="readonly",
            font=FONT_UI)
        self.engine_combo.current(0)
        self.engine_combo.pack(fill="x", pady=(5, 0))

        drow = tk.Frame(g1, bg=SURFACE)
        drow.pack(fill="x", pady=(12, 0))
        tk.Label(drow, text="抠图深度", bg=SURFACE, fg=INK,
                 font=FONT_SMALL).pack(side="left")
        self.depth_value_var = tk.StringVar(value=str(DEFAULT_DEPTH))
        tk.Label(drow, textvariable=self.depth_value_var, bg=SURFACE,
                 fg=BRAND_DEEP, font=FONT_MONO).pack(side="right")

        self.depth_scale = DepthSlider(g1, value=DEFAULT_DEPTH,
                                       command=self.on_depth_change)
        self.depth_scale.pack(fill="x", pady=(6, 2))
        tk.Label(g1, text="50 = 原效果 · 调小留发丝 · 调大收边缘",
                 bg=SURFACE, fg=INK_3, font=FONT_TINY).pack(anchor="w")

        # 2. 底色
        g2 = self._section(box, "底色")
        swatches = tk.Frame(g2, bg=SURFACE)
        swatches.pack(fill="x")
        self.swatch_cells = []
        self._swatch_photos = []
        for i, (name, spec) in enumerate(PRESETS):
            cell = tk.Frame(swatches, bg=SURFACE, highlightthickness=2,
                            highlightbackground=SURFACE, bd=0, cursor="hand2")
            cell.grid(row=0, column=i, padx=(0, 2))
            if is_gradient(spec):
                thumb = make_background((30, 22), spec).convert("RGB")
                photo = ImageTk.PhotoImage(thumb)
                self._swatch_photos.append(photo)
                chip = tk.Label(cell, image=photo, bd=0, cursor="hand2",
                                highlightthickness=1,
                                highlightbackground=LINE_STRONG)
            else:
                chip = tk.Frame(cell, bg=hex_of(spec), width=30, height=22,
                                cursor="hand2", highlightthickness=1,
                                highlightbackground=LINE_STRONG)
            chip.pack(padx=1, pady=(1, 2))
            if not is_gradient(spec):
                chip.pack_propagate(False)
            hint = f"{name} · {spec_text(spec)}"
            chip.bind("<Button-1>", lambda _e, idx=i: self.on_preset_color(idx))
            chip.bind("<Enter>", lambda _e, t=hint: self.status_var.set(t))
            label = tk.Label(cell, text=name, bg=SURFACE, fg=INK_3,
                             font=FONT_TINY, cursor="hand2")
            label.pack()
            label.bind("<Button-1>", lambda _e, idx=i: self.on_preset_color(idx))
            self.swatch_cells.append(cell)

        hrow = tk.Frame(g2, bg=SURFACE)
        hrow.pack(fill="x", pady=(10, 0))
        self.color_preview = tk.Label(
            hrow, bg=spec_hex(PRESETS[self.preset_index][1], mid=True), width=3,
            relief="flat", bd=0, highlightthickness=1,
            highlightbackground=LINE_STRONG)
        self.color_preview.pack(side="left", ipady=3)
        self.hex_var = tk.StringVar()
        self.hex_entry = ttk.Entry(hrow, textvariable=self.hex_var,
                                   font=FONT_MONO, width=9)
        self.hex_entry.pack(side="left", fill="x", expand=True, padx=(6, 4))
        self.hex_entry.bind("<KeyRelease>", self.on_hex_change)
        ttk.Button(hrow, text="取色", width=4, command=self.pick_color).pack(side="left")
        tk.Label(g2, text="输入 HEX 自定义，如 #438EDB", bg=SURFACE, fg=INK_3,
                 font=FONT_TINY).pack(anchor="w", pady=(6, 0))
        self._sync_swatches()

        # 3. 导出
        g3 = self._section(box, "导出")
        tk.Label(g3, text="路径", bg=SURFACE, fg=INK_3,
                 font=FONT_SMALL).pack(anchor="w")
        prow = tk.Frame(g3, bg=SURFACE)
        prow.pack(fill="x", pady=(5, 0))
        self.export_var = tk.StringVar(value=self.export_dir)
        ttk.Entry(prow, textvariable=self.export_var).pack(
            side="left", fill="x", expand=True)
        ttk.Button(prow, text="浏览", width=4,
                   command=self.choose_export_dir).pack(side="left", padx=(4, 0))
        ttk.Button(prow, text="打开", width=4,
                   command=self.open_export_dir).pack(side="left", padx=(4, 0))

        frow = tk.Frame(g3, bg=SURFACE)
        frow.pack(fill="x", pady=(10, 0))
        tk.Label(frow, text="格式", bg=SURFACE, fg=INK,
                 font=FONT_SMALL).pack(side="left")
        self.format_combo = ttk.Combobox(
            frow, values=("JPG", "PNG"), state="readonly", width=6, font=FONT_UI)
        self.format_combo.current(0)
        self.format_combo.pack(side="left", padx=(8, 0))
        self.format_combo.bind("<<ComboboxSelected>>",
                               lambda _e: self._sync_export_hint())

        # 仅导出已处理项：自定义开关（圆点滑块），右侧实时给出数量
        self.only_row = tk.Frame(g3, bg=SURFACE)
        self.only_row.pack(fill="x", pady=(10, 0))
        self.only_switch = tk.Canvas(self.only_row, width=30, height=17,
                                     bg=SURFACE, highlightthickness=0,
                                     cursor="hand2")
        self.only_switch.pack(side="left")
        self.only_switch.bind("<Button-1>", lambda _e: self.toggle_only_processed())
        tk.Label(self.only_row, text="仅导出已处理项", bg=SURFACE, fg=INK,
                 font=FONT_SMALL, cursor="hand2").pack(side="left", padx=(8, 0))
        self.only_count = tk.StringVar(value="0 / 0")
        tk.Label(self.only_row, textvariable=self.only_count, bg=SURFACE,
                 fg=INK_3, font=FONT_MONO).pack(side="right")
        self._paint_switch()

        self.export_hint = tk.Label(
            g3, text="保持原文件名 / 分辨率 / DPI，同名时询问",
            bg=SURFACE, fg=INK_3, font=FONT_TINY, anchor="w", justify="left")
        self.export_hint.pack(anchor="w", pady=(6, 0))
        self._sync_export_hint()

    def _paint_switch(self):
        canvas = self.only_switch
        canvas.delete("all")
        on = self.only_processed.get()
        track = BRAND if on else LINE_STRONG
        pill(canvas, 0, 1, 30, 15, track)
        knob_x = 16 if on else 2
        canvas.create_oval(knob_x, 2, knob_x + 13, 15, fill="#FFFFFF",
                           outline=track)

    def toggle_only_processed(self):
        self.only_processed.set(not self.only_processed.get())
        self._paint_switch()
        self._sync_export_hint()

    def _sync_export_hint(self):
        """让按钮文案与提示文字提前说明本次会导出什么。"""
        total = len(self.items)
        done = sum(1 for item in self.items if item.get("result") is not None)
        self.only_count.set(f"{done} / {total}")
        only = self.only_processed.get()
        count = done if only else total
        label = f"导出已处理（{count}）" if only else "导出全部"
        if hasattr(self, "export_button"):
            self.export_button.configure(text=label)
        if only and done == 0:
            self.export_hint.configure(
                text="当前没有已处理项，先点上方「开始换底色」", fg=BRAND_DEEP)
        elif only:
            self.export_hint.configure(
                text=f"只导出已处理的 {done} 张，未处理的跳过", fg=INK_3)
        else:
            self.export_hint.configure(
                text="保持原文件名 / 分辨率 / DPI，同名时询问", fg=INK_3)

    def _section(self, parent, title, pady=(0, 10)):
        """白色工具面板：标题 + 细分隔线 + 内容区。"""
        card = tk.Frame(parent, bg=SURFACE, highlightthickness=1,
                        highlightbackground=LINE)
        card.pack(fill="x", pady=pady)
        head = tk.Frame(card, bg=SURFACE)
        head.pack(fill="x")
        tk.Label(head, text=title, bg=SURFACE, fg=INK, font=FONT_GROUP).pack(
            side="left", padx=(12, 8), pady=(9, 8))
        tk.Frame(head, bg=LINE, height=1).pack(side="bottom", fill="x")
        body = tk.Frame(card, bg=SURFACE)
        body.pack(fill="x", padx=12, pady=(9, 11))
        return body

    def _bind_shortcuts(self):
        self.root.bind("<Left>", lambda e: self._arrow_nav(e, -1))
        self.root.bind("<Right>", lambda e: self._arrow_nav(e, 1))
        self.root.bind("<Control-o>", lambda e: self.import_images())
        self.root.bind("<Control-O>", lambda e: self.import_images())
        self.root.bind("<Control-e>", lambda e: self.export_results())
        self.root.bind("<Control-E>", lambda e: self.export_results())

    def _arrow_nav(self, event, step):
        """方向键翻页；焦点在输入框时不拦截，让光标正常移动。"""
        focused = self.root.focus_get()
        if isinstance(focused, (tk.Entry, ttk.Entry, ttk.Combobox, tk.Text)):
            return
        if step < 0:
            self.prev_image()
        else:
            self.next_image()

    # ---- Colour controls ----
    def _sync_swatches(self):
        custom = self.hex_var.get().strip()
        for i, cell in enumerate(self.swatch_cells):
            selected = (not custom and i == self.preset_index)
            cell.configure(highlightbackground=BRAND if selected else SURFACE)
        try:
            color = spec_hex(self._selected_color(), mid=True)
        except Exception:
            color = spec_hex(PRESETS[self.preset_index][1], mid=True)
        self.color_preview.configure(bg=color)

    def on_preset_color(self, idx):
        self.preset_index = idx
        self.hex_var.set("")
        self._sync_swatches()
        self.status_var.set(
            f"底色已设为 {PRESETS[idx][0]} · {spec_text(PRESETS[idx][1])}")

    def on_hex_change(self, _event=None):
        self._sync_swatches()

    def pick_color(self):
        chosen = colorchooser.askcolor(
            title="选择底色",
            initialcolor=spec_hex(self._selected_color()))
        if chosen and chosen[1]:
            self.hex_var.set(chosen[1].upper())
            self._sync_swatches()
            self.status_var.set(f"自定义底色 {self.hex_var.get()}")

    def _selected_color(self):
        custom = self.hex_var.get().strip()
        if custom:
            try:
                return parse_hex(custom)
            except ValueError:
                pass
        return PRESETS[self.preset_index][1]

    def on_depth_change(self, _value=None):
        self.depth_value_var.set(str(self.depth_scale.get()))

    # ---- Paths ----
    def choose_export_dir(self):
        folder = filedialog.askdirectory(
            title="选择导出路径", initialdir=self.export_var.get() or exe_dir())
        if folder:
            self.export_var.set(folder)
            self.export_dir = folder

    def open_export_dir(self):
        folder = self.export_var.get().strip()
        if folder and os.path.isdir(folder):
            try:
                if sys.platform == "win32":
                    os.startfile(folder)
                elif sys.platform == "darwin":
                    os.system(f'open "{folder}"')
                else:
                    os.system(f'xdg-open "{folder}"')
            except Exception as exc:
                messagebox.showwarning("提示", f"无法打开路径：{exc}")
        else:
            messagebox.showinfo("提示", "该路径尚不存在，导出后会自动创建。")

    # ---- Workflow ----
    def import_images(self):
        paths = filedialog.askopenfilenames(
            title="选择要批量处理的图片",
            filetypes=(
                ("图片文件", "*.jpg *.jpeg *.png *.bmp *.webp"),
                ("所有文件", "*.*"),
            ),
        )
        if not paths:
            return
        first_new = len(self.items)
        added = 0
        for path in paths:
            try:
                with Image.open(path) as img:
                    pil = ImageOps.exif_transpose(img).convert("RGB")
                    dpi = img.info.get("dpi")
                self.items.append({
                    "path": path, "original": pil, "result": None,
                    "dpi": dpi, "size": pil.size,
                    "name": os.path.basename(path),
                    "thumb": make_thumb(pil),
                })
                added += 1
            except Exception as exc:
                print(f"skip {path}: {exc}")
        if added:
            self.index = first_new
        self.refresh_list()
        self._scroll_to(self.index)
        self._sync_export_hint()
        self.status_var.set(f"已导入 {added} 张，共 {len(self.items)} 张")

    def refresh_list(self):
        self.queue_count.set(str(len(self.items)))
        self.queue_chip.itemconfigure(self.queue_chip_text,
                                      text=str(len(self.items)))
        for child in self.film_inner.winfo_children():
            child.destroy()
        self._row_widgets = []
        # 队列变化后，超出范围的勾选要一并清掉
        self.checked = {k for k in self.checked if k < len(self.items)}
        if not self.items:
            self._film_empty = tk.Label(
                self.film_inner, text="还没有图片\n点上方「导入」添加",
                bg=SURFACE, fg=INK_3, font=FONT_SMALL, justify="center")
            self._film_empty.pack(pady=28)
            self._bind_wheel(self._film_empty)
            self._sync_bulk_bar()
            self.show_preview()
            return
        for i, item in enumerate(self.items):
            self._row_widgets.append(self._film_row(i, item))
        self._sync_bulk_bar()
        self.show_preview()

    def _update_row(self, i):
        if i >= len(self._row_widgets) or i >= len(self.items):
            return
        widgets = self._row_widgets[i]
        done = self.items[i].get("result") is not None
        widgets["dot"].configure(bg=SUCCESS if done else LINE_STRONG)
        widgets["status"].configure(text="已处理" if done else "待处理",
                                    fg=SUCCESS if done else INK_3)

    def _paint(self, widget, bg):
        """递归重刷行底色（除缩略图描边与状态点外）。"""
        if isinstance(widget, (tk.Frame, tk.Label)):
            widget.configure(bg=bg)
        for child in widget.winfo_children():
            self._paint(child, bg)

    def _set_selected(self):
        for i, widgets in enumerate(self._row_widgets):
            if i >= len(self.items):
                return
            selected = (i == self.index)
            bg = BRAND_SOFT if selected else SURFACE
            self._paint(widgets["row"], bg)
            widgets["bar"].configure(bg=BRAND if selected else bg)
            widgets["holder"].configure(bg=LINE_STRONG)
            done = self.items[i].get("result") is not None
            widgets["dot"].configure(bg=SUCCESS if done else LINE_STRONG)
            widgets["status"].configure(fg=SUCCESS if done else INK_3)
            widgets["name"].configure(fg=INK)

    def select_image(self, i):
        if not self.items or i >= len(self.items):
            return
        self.index = i
        self._set_selected()
        self._render_stage()

    def _scroll_to(self, i):
        self.root.update_idletasks()
        if i >= len(self._row_widgets):
            return
        row = self._row_widgets[i]["row"]
        total = self.film_inner.winfo_height()
        view_h = self.film_canvas.winfo_height()
        if total <= 0 or view_h <= 0:
            return
        y = row.winfo_y()
        h = row.winfo_height()
        top = self.film_canvas.canvasy(0)
        if y < top:
            self.film_canvas.yview_moveto(y / total)
        elif y + h > top + view_h:
            self.film_canvas.yview_moveto(max(0.0, (y + h - view_h) / total))

    def _render_stage(self):
        self._stage_job = None
        if not self.items:
            self.empty_title.set("尚未导入图片")
            self.empty_hint.set("点左上角「导入」选择图片")
            self._stage_show("empty")
            self.stage_title.configure(text="未选择图片")
            self.stage_meta.configure(text="导入图片后可在此预览")
            self.page_var.set("0 / 0")
            return

        item = self.items[self.index]
        w, h = item["size"]
        self.stage_title.configure(text=elide(item["name"], FONT_STAGE, 380))
        self.stage_meta.configure(
            text=f"{w}×{h} · {dpi_text(item['dpi'])} · "
                 f"{'JPG' if self.format_combo.get() == 'JPG' else 'PNG'} 输出")
        self.page_var.set(f"{self.index + 1} / {len(self.items)}")

        result = item.get("result")
        mode = self.view_mode
        if mode != "orig" and result is None:
            self.empty_title.set("尚无处理结果")
            self.empty_hint.set("点右侧「开始换底色」生成效果")
            self._stage_show("empty")
            return

        box_w, box_h = self._stage_size()
        if mode == "orig":
            thumb = ImageOps.contain(item["original"], (box_w, box_h),
                                     Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(thumb)
            self._stage_photos = [photo]
            self.single_label.configure(image=photo)
            self._stage_show("single")
        elif mode == "result":
            thumb = ImageOps.contain(result, (box_w, box_h),
                                     Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(thumb)
            self._stage_photos = [photo]
            self.single_label.configure(image=photo)
            self._stage_show("single")
        else:
            half = (max(120, box_w // 2 - 26), max(120, box_h - 28))
            pa = ImageTk.PhotoImage(
                ImageOps.contain(item["original"], half, Image.Resampling.LANCZOS))
            pb = ImageTk.PhotoImage(
                ImageOps.contain(result, half, Image.Resampling.LANCZOS))
            self._stage_photos = [pa, pb]
            self.cmp_a.configure(image=pa)
            self.cmp_b.configure(image=pb)
            self._stage_show("compare")

    def show_preview(self):
        self._set_selected()
        self._render_stage()

    def prev_image(self):
        if not self.items:
            return
        self.index = (self.index - 1) % len(self.items)
        self._set_selected()
        self._scroll_to(self.index)
        self._render_stage()

    def next_image(self):
        if not self.items:
            return
        self.index = (self.index + 1) % len(self.items)
        self._set_selected()
        self._scroll_to(self.index)
        self._render_stage()

    def clear_all(self):
        if self.processing:
            messagebox.showinfo("提示", "正在处理中，请稍后再清空")
            return
        self.items = []
        self.index = 0
        self.checked.clear()
        self.refresh_list()
        self._sync_export_hint()
        self.progress["value"] = 0
        self.pct_var.set("0%")
        self.status_var.set("已清空队列")

    def start_process(self):
        if self.processing:
            return
        if not self.items:
            messagebox.showwarning("提示", "请先批量导入图片")
            return
        try:
            color = self._selected_color()
        except ValueError as exc:
            messagebox.showwarning("提示", str(exc))
            return

        engine_key = "hivision" if self.engine_combo.current() == 0 else "liying"
        depth = self.depth_scale.get()
        for item in self.items:
            item["result"] = None
        self.checked.clear()
        self.refresh_list()
        self._sync_export_hint()

        self.processing = True
        self.progress["value"] = 0
        self.pct_var.set("0%")
        self.status_var.set("正在初始化模型…")
        threading.Thread(
            target=self._worker, args=(engine_key, color, depth), daemon=True
        ).start()
        if not self.polling:
            self.polling = True
            self.root.after(100, self._poll_queue)

    def _worker(self, engine_key, color, depth):
        try:
            if engine_key == "hivision":
                model_path = res(os.path.join("models", "hivision_modnet.onnx"))
                matte = lambda bgr: hivision_matting(bgr, model_path)
            else:
                model_path = res(os.path.join("models", "RMBG-1.4-model.onnx"))
                rmbg = LiYingRMBG(model_path)
                matte = rmbg.matting_to_rgba

            total = len(self.items)
            for i, item in enumerate(self.items):
                try:
                    bgr = cv2.imdecode(
                        np.fromfile(item["path"], dtype=np.uint8),
                        cv2.IMREAD_COLOR,
                    )
                    if bgr is None:
                        raise ValueError("无法读取图片")
                    rgba = matte(bgr)
                    rgba = adjust_matte_depth(rgba, depth)
                    background = make_background(rgba.size, color)
                    result = Image.alpha_composite(background, rgba).convert("RGB")
                    if result.size != item["size"]:
                        result = result.resize(item["size"], Image.Resampling.LANCZOS)
                    self.msg_queue.put(("result", i, result))
                except Exception as exc:
                    self.msg_queue.put(("error", i, str(exc)))
                self.msg_queue.put(("progress", (i + 1) / total, ""))
        except Exception as exc:
            self.msg_queue.put(("fatal", -1, str(exc)))
        self.msg_queue.put(("done", None, None))

    def _poll_queue(self):
        last_error = None
        done = False
        try:
            while True:
                msg = self.msg_queue.get_nowait()
                kind = msg[0]
                if kind == "result":
                    i, result = msg[1], msg[2]
                    self.items[i]["result"] = result
                    self._update_row(i)
                    if i == self.index:
                        self._render_stage()
                elif kind == "progress":
                    value = msg[1] * 100
                    self.progress["value"] = value
                    self.pct_var.set(f"{int(value)}%")
                elif kind == "error":
                    last_error = f"第 {msg[1] + 1} 张处理失败：{msg[2]}"
                elif kind == "fatal":
                    last_error = f"引擎错误：{msg[2]}"
                elif kind == "done":
                    done = True
        except queue.Empty:
            pass

        if last_error:
            self.status_var.set(last_error)
        elif done:
            count = sum(1 for item in self.items if item.get("result") is not None)
            self.status_var.set(f"处理完成，共 {count} / {len(self.items)} 张")
        elif self.processing:
            self.status_var.set("正在批量换底色…")

        if done:
            self.processing = False
            self.polling = False
            self.progress["value"] = 100
            self.pct_var.set("100%")
            self._sync_export_hint()
            if self.view_mode == "orig" and self.items and \
                    self.items[self.index].get("result") is not None:
                self.view_mode = "compare"
                self._sync_segment()
                self._render_stage()
        else:
            self.root.after(100, self._poll_queue)

    def export_results(self):
        only = self.only_processed.get()
        if only:
            results = [item for item in self.items
                       if item.get("result") is not None]
            if not results:
                messagebox.showwarning(
                    "提示", "已开启「仅导出已处理项」，但当前没有已处理结果。\n"
                            "请先执行批量换底色，或关闭该开关。")
                return
        else:
            results = [item for item in self.items
                       if item.get("result") is not None]
            pending = len(self.items) - len(results)
            if not results:
                messagebox.showwarning("提示", "请先执行批量换底色")
                return
            if pending:
                answer = messagebox.askyesnocancel(
                    "有未处理的图片",
                    f"队列中共 {len(self.items)} 张，其中 {pending} 张尚未处理。\n\n"
                    "是：只导出已处理的 {0} 张\n"
                    "否：返回，先处理全部\n".format(len(results)),
                    icon="question")
                if answer is None or answer is False:
                    self.status_var.set("已取消导出，未处理的图片仍在队列中")
                    return
        folder = self.export_var.get().strip()
        if not folder:
            messagebox.showwarning("提示", "请先选择导出路径")
            return
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception as exc:
            messagebox.showwarning("提示", f"无法创建导出路径：{exc}")
            return
        self.export_dir = folder

        fmt = self.format_combo.get()
        ext = "png" if fmt == "PNG" else "jpg"
        overwrite_all = None
        saved = 0
        skipped = 0

        for item in results:
            stem = os.path.splitext(item["name"])[0]
            path = os.path.join(folder, f"{stem}.{ext}")
            if os.path.exists(path):
                if overwrite_all is None:
                    answer = messagebox.askyesnocancel(
                        "文件已存在",
                        f"导出目录中已存在同名文件：\n\n{os.path.basename(path)}\n\n"
                        "是：覆盖本文件及后续所有同名文件\n"
                        "否：跳过本文件及后续所有同名文件\n"
                        "取消：停止本次导出",
                        icon="question",
                    )
                    if answer is None:
                        self.status_var.set("已取消导出")
                        return
                    overwrite_all = bool(answer)
                if not overwrite_all:
                    skipped += 1
                    continue

            save_kwargs = {}
            if item["dpi"]:
                save_kwargs["dpi"] = item["dpi"]
            try:
                if fmt == "JPG":
                    item["result"].save(path, "JPEG", quality=95, **save_kwargs)
                else:
                    item["result"].save(path, "PNG", **save_kwargs)
                saved += 1
            except Exception as exc:
                print(f"导出失败 {os.path.basename(path)}：{exc}")

        tail = f"，跳过 {skipped} 个同名文件" if skipped else ""
        self.status_var.set(f"已导出 {saved} 张到 {folder}{tail}")
        messagebox.showinfo(
            "导出完成",
            f"已导出 {saved} 张图片到：\n{folder}\n\n"
            f"保持原文件名、原分辨率与原 DPI。{tail}")

    def show_license(self):
        text = (
            f"图片批量换底色  v{APP_VERSION}\n\n"
            "本程序的抠图算法与模型来自两个上游开源项目：\n\n"
            "1. HivisionIDPhotos (Zeyi-Lin/HivisionIDPhotos)\n"
            "   Apache-2.0 许可证，使用其 MODNet 抠图流程。\n\n"
            "2. LiYing (aoguai/LiYing)\n"
            "   AGPL-3.0 许可证，使用其 RMBG-1.4 抠图流程。\n\n"
            "由于组合了 AGPL-3.0 代码，本程序整体按 AGPL-3.0 提供。\n"
            "完整许可证文本（Apache-2.0 / AGPL-3.0）已内置在本程序内，\n"
            "单文件版无需外置任何文件；源码目录 licenses 文件夹中亦有副本。\n\n"
            "模型权重版权归各自作者所有。\n"
        )
        messagebox.showinfo("授权说明", text)

    # ---------- GitHub 自动更新 ----------

    def check_update(self):
        """手动触发版本检查（后台线程 + UI 主线程回调）。"""
        updater = Updater()

        # 主线程转发器：把后台回调通过 root.after 切到 Tk 主线程
        def to_ui(fn):
            return lambda *a, **kw: self.root.after(0, fn, *a, **kw)

        self.status_var.set("正在检查更新…")
        self.root.update_idletasks()

        updater.check(
            current_version=APP_VERSION,
            on_latest=to_ui(self._on_update_latest),
            on_available=to_ui(self._on_update_available),
            on_error=to_ui(self._on_update_error),
        )

    def _on_update_latest(self):
        self.status_var.set("已是最新版本 v" + APP_VERSION)
        messagebox.showinfo(
            "检查更新",
            f"当前已是最新版本  v{APP_VERSION}\n\n"
            "继续保持使用～")

    def _on_update_available(self, info):
        new_ver = info["version"]
        body = info.get("body", "").strip() or "（暂无更新说明）"
        pub = info.get("published_at", "")
        # 截断过长的更新日志
        if len(body) > 600:
            body = body[:600] + "\n\n...（更新日志过长，完整内容请去 GitHub Release 页查看）"

        self.status_var.set(f"发现新版本 {new_ver}")

        # 自定义「发现新版本」对话框 —— 比 messagebox 更丰富
        dlg = tk.Toplevel(self.root)
        dlg.title("发现新版本")
        dlg.geometry("520x440")
        dlg.configure(bg=SURFACE)
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        # 居中
        dlg.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - 520) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - 440) // 2
        dlg.geometry(f"+{x}+{y}")

        # 标题区
        head = tk.Frame(dlg, bg=SURFACE)
        head.pack(fill="x", padx=24, pady=(20, 14))

        tk.Label(head, text="🎉 有新版本可用", bg=SURFACE, fg=BRAND,
                 font=FONT_BRAND).pack(anchor="w")

        ver_row = tk.Frame(head, bg=SURFACE)
        ver_row.pack(anchor="w", pady=(8, 0))
        tk.Label(ver_row, text=f"当前版本  v{APP_VERSION}", bg=SURFACE,
                 fg=INK_3, font=FONT_UI).pack(side="left")
        tk.Label(ver_row, text=" → ", bg=SURFACE, fg=INK_3,
                 font=FONT_UI).pack(side="left")
        tk.Label(ver_row, text=f"最新版本  {new_ver}", bg=SURFACE,
                 fg=BRAND_DEEP, font=FONT_STAGE).pack(side="left")
        if pub:
            tk.Label(ver_row, text=f"   发布于 {pub[:10]}", bg=SURFACE,
                     fg=INK_3, font=FONT_SMALL).pack(side="left", padx=(10, 0))

        tk.Frame(dlg, bg=LINE, height=1).pack(fill="x", padx=24)

        # 更新日志
        log_wrap = tk.Frame(dlg, bg=SURFACE)
        log_wrap.pack(fill="both", expand=True, padx=24, pady=(14, 14))

        tk.Label(log_wrap, text="更新说明", bg=SURFACE, fg=INK,
                 font=FONT_GROUP).pack(anchor="w", pady=(0, 6))

        log_frame = tk.Frame(log_wrap, bg=SURFACE)
        log_frame.pack(fill="both", expand=True)
        text = tk.Text(log_frame, height=10, wrap="word", font=FONT_SMALL,
                       bg=SURFACE_ALT, fg=INK, relief="flat",
                       borderwidth=0, padx=10, pady=8, cursor="arrow")
        text.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(log_frame, orient="vertical", command=text.yview)
        scroll.pack(side="right", fill="y")
        text.configure(yscrollcommand=scroll.set, state="normal")
        text.insert("1.0", body)
        text.configure(state="disabled")

        tk.Frame(dlg, bg=LINE, height=1).pack(fill="x", padx=24)

        # 按钮区
        btn_row = tk.Frame(dlg, bg=SURFACE)
        btn_row.pack(fill="x", padx=24, pady=(14, 20))

        # 下载进度条（初始隐藏）
        progress_frame = tk.Frame(btn_row, bg=SURFACE)
        progress_var = tk.StringVar(value="")
        pct_var = tk.StringVar(value="")
        bar = ttk.Progressbar(progress_frame, mode="determinate", length=300, maximum=100)
        bar.pack(side="left")
        tk.Label(progress_frame, textvariable=pct_var, bg=SURFACE, fg=BRAND_DEEP,
                 font=FONT_MONO, width=4).pack(side="left", padx=(8, 0))

        def start_download():
            update_btn.configure(state="disabled", text="下载中…")
            cancel_btn.pack(padx=(6, 0))
            progress_frame.pack(side="left", padx=(0, 10))
            bar["value"] = 0
            pct_var.set("0%")

            def to_ui(fn):
                return lambda *a, **kw: dlg.after(0, fn, *a, **kw)

            updater = Updater()
            updater.download(
                download_url=info["download_url"],
                on_progress=to_ui(lambda pct: (bar.configure(value=pct), pct_var.set(f"{pct}%"))),
                on_done=to_ui(lambda bat: _on_download_done(bat)),
                on_error=to_ui(lambda msg: _on_download_error(msg)),
                on_cancel=to_ui(lambda: _on_cancel()),
            )

        def _on_download_done(bat_path):
            bar["value"] = 100
            pct_var.set("100%")
            dlg.destroy()
            if messagebox.askyesno(
                    "下载完成",
                    f"新版本 {new_ver} 已下载完成！\n\n"
                    "点击「是」将关闭当前程序并自动更新，\n"
                    "完成后新版本会自动启动。",
                    icon="info"):
                dlg.destroy()
                # 关所有窗口
                for child in self.root.winfo_children():
                    try:
                        child.destroy()
                    except Exception:
                        pass
                self.root.update()
                run_update_bat(bat_path)

        def _on_download_error(msg):
            update_btn.configure(state="normal", text="立即更新")
            progress_frame.pack_forget()
            messagebox.showerror("下载失败", f"无法下载更新：\n\n{msg}")

        def _on_cancel():
            update_btn.configure(state="normal", text="立即更新")
            progress_frame.pack_forget()
            self.status_var.set("已取消更新下载")

        update_btn = tk.Button(
            btn_row, text="立即更新", command=start_download,
            bg=BRAND, fg="#FFFFFF", font=FONT_GROUP,
            activebackground=BRAND_DEEP, activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=20, pady=8, cursor="hand2")
        update_btn.pack(side="right")

        cancel_btn = tk.Button(
            btn_row, text="取消", command=lambda: (updater.cancel(), _on_cancel()),
            bg=SURFACE, fg=INK_2, font=FONT_UI,
            activebackground=SURFACE_ALT, activeforeground=INK,
            relief="flat", bd=0, padx=14, pady=8, cursor="hand2")
        # 取消按钮初始隐藏，开始下载后显示
        updater_ref = Updater()  # 用于 cancel

        # 以后手动更新 updater_ref 的 _cancel
        def cancel_download():
            updater_ref._cancel = True
            _on_cancel()

        cancel_btn.configure(command=cancel_download)
        # 让 start_download 里用同一个 updater 实例
        original_start = start_download

        def wrapped_start():
            nonlocal updater_ref
            updater_ref = Updater()
            cancel_btn.pack(padx=(6, 0))
            original_start()

        update_btn.configure(command=wrapped_start)

        tk.Button(
            btn_row, text="跳过此版本", command=dlg.destroy,
            bg=SURFACE, fg=INK_2, font=FONT_UI,
            activebackground=SURFACE_ALT, activeforeground=INK,
            relief="flat", bd=0, padx=14, pady=8, cursor="hand2"
        ).pack(side="right", padx=(0, 6))

        tk.Button(
            btn_row, text="查看 Release 页",
            command=lambda: self._open_url(info["html_url"]),
            bg=SURFACE, fg=BRAND_DEEP, font=FONT_UI,
            activebackground=BRAND_SOFT, activeforeground=BRAND_DEEP,
            relief="flat", bd=0, padx=14, pady=8, cursor="hand2"
        ).pack(side="right", padx=(0, 6))

        self._update_dlg = dlg

    def _on_update_error(self, msg):
        self.status_var.set("更新检查失败")
        messagebox.showwarning(
            "检查更新",
            f"检查更新时出现问题：\n\n{msg}\n\n"
            "请检查网络连接，或稍后重试。")

    @staticmethod
    def _open_url(url):
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass


def selftest():
    """Headless smoke test for the frozen bundle."""
    width, height = 512, 512
    synthetic = np.full((height, width, 3), 235, dtype=np.uint8)
    cv2.circle(synthetic, (256, 280), 150, (90, 140, 200), -1)
    cv2.circle(synthetic, (256, 190), 70, (190, 150, 120), -1)

    checks = (
        ("hivision", os.path.join("models", "hivision_modnet.onnx")),
        ("liying", os.path.join("models", "RMBG-1.4-model.onnx")),
    )
    out_dir = os.path.join(exe_dir(), "selftest_output")
    os.makedirs(out_dir, exist_ok=True)

    for name, relative in checks:
        model_path = res(relative)
        if not os.path.exists(model_path):
            raise FileNotFoundError(model_path)
        if name == "hivision":
            rgba = hivision_matting(synthetic, model_path)
        else:
            rgba = LiYingRMBG(model_path).matting_to_rgba(synthetic)
        alpha = np.array(rgba)[:, :, 3]
        background = Image.new("RGBA", rgba.size, (67, 142, 219, 255))
        result = Image.alpha_composite(background, rgba).convert("RGB")
        output_path = os.path.join(out_dir, f"selftest_{name}.png")
        result.save(output_path)
        print(f"{name}: model=OK size={rgba.size} alpha_min={alpha.min()} alpha_max={alpha.max()} saved={output_path}")


def main():
    if "--selftest" in sys.argv:
        selftest()
        return
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()

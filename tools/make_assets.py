"""生成界面图形资产：应用图标（ICO/PNG）、顶栏 Logo、空状态插画。

设计语言与 v3.2「NF Skin」一致：墨色 #2C3138 主色、纯白卡面、8pt 栅格。
全部用 PIL 以 4x 超采样绘制后降采样，保证 16~256px 各尺寸边缘干净。
"""

import os

from PIL import Image, ImageChops, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.abspath(os.path.join(HERE, "..", "assets"))
os.makedirs(ASSETS, exist_ok=True)

# --- Design tokens（照搬 NF Graphic nfcore.py 的 T 类）---
RED = (44, 49, 56)          # #2C3138 NF INK：主色
RED_TOP = (52, 58, 66)      # #343A42 渐变亮端
RED_BOT = (35, 40, 46)      # #23282E 渐变暗端
WHITE = (255, 255, 255)

ICO_SIZES = (256, 128, 64, 48, 32, 24, 16)


def build_icon(master=1024):
    """红底圆角方块 + 白色照片卡 + 人像剪影。"""
    s = master

    # 1) 竖向渐变底
    base = Image.new("RGB", (s, s))
    d = ImageDraw.Draw(base)
    for y in range(s):
        t = y / (s - 1)
        d.line(
            [(0, y), (s, y)],
            fill=tuple(int(RED_TOP[i] + (RED_BOT[i] - RED_TOP[i]) * t) for i in range(3)),
        )

    # 2) 圆角外轮廓
    outer_mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(outer_mask).rounded_rectangle((0, 0, s - 1, s - 1), radius=220, fill=255)
    icon = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    icon.paste(base, (0, 0), outer_mask)

    # 3) 卡面几何
    card = {
        "box": (int(s * 0.156), int(s * 0.125), int(s * 0.844), int(s * 0.875)),
        "r": int(s * 0.094),
    }
    card_mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(card_mask).rounded_rectangle(card["box"], radius=card["r"], fill=255)

    # 4) 卡面投影（柔和、克制，用于小尺寸分离度）
    shadow = Image.new("L", (s, s), 0)
    b = card["box"]
    off = int(s * 0.022)
    ImageDraw.Draw(shadow).rounded_rectangle(
        (b[0], b[1] + off, b[2], b[3] + off), radius=card["r"], fill=115
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(int(s * 0.028)))
    shadow = ImageChops.multiply(shadow, outer_mask)
    shade = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    shade.putalpha(shadow)
    icon = Image.alpha_composite(icon, shade)

    # 5) 白色卡面
    plate = Image.new("RGBA", (s, s), WHITE + (255,))
    plate.putalpha(card_mask)
    icon = Image.alpha_composite(icon, plate)

    # 6) 人像剪影（头部圆 + 肩部圆角），裁进卡面内
    bust_mask = Image.new("L", (s, s), 0)
    bd = ImageDraw.Draw(bust_mask)
    cx = s // 2
    head_cy, head_rx, head_ry = int(s * 0.422), int(s * 0.117), int(s * 0.125)
    bd.ellipse(
        (cx - head_rx, head_cy - head_ry, cx + head_rx, head_cy + head_ry), fill=255
    )
    bd.rounded_rectangle(
        (int(s * 0.258), int(s * 0.641), int(s * 0.742), int(s * 0.99)),
        radius=int(s * 0.166),
        fill=255,
    )
    bust_mask = ImageChops.multiply(bust_mask, card_mask)
    bust = Image.new("RGBA", (s, s), RED + (255,))
    bust.putalpha(bust_mask)
    icon = Image.alpha_composite(icon, bust)

    return icon


def build_empty_state(scale=2):
    """空状态插画：浅灰描边相框 + 相片图标 + 三个底色点。"""
    w, h = 360, 200
    S = scale
    im = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    line = (206, 214, 225)      # #CED6E1 描边
    glyph = (176, 186, 200)     # #B0BAC8 图形
    fill_soft = (205, 213, 224) # #CDD5E0 填充

    def px(v):
        return int(round(v * S))

    # 外框
    d.rounded_rectangle(
        (px(7), px(7), px(w - 7), px(h - 7)),
        radius=px(16), outline=line, width=max(1, px(1.2)),
    )

    # 相片卡片
    box = (px(120), px(42), px(240), px(138))
    d.rounded_rectangle(box, radius=px(9), outline=glyph, width=px(2.6))
    # 太阳
    d.ellipse((px(135), px(58), px(151), px(74)), fill=fill_soft)
    # 山形
    d.polygon(
        [(px(126), px(130)), (px(158), px(96)), (px(178), px(118)),
         (px(196), px(102)), (px(234), px(130))],
        fill=fill_soft,
    )

    # 三个底色点：白 / 蓝 / 墨
    cy = px(166)
    for i, (cx, colour, outline) in enumerate(
        [(px(148), (255, 255, 255), glyph), (px(180), (67, 142, 219), None),
         (px(212), RED, None)]
    ):
        r = px(8)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=colour + (255,), outline=outline,
                  width=px(2) if outline else 0)

    return im.resize((w, h), Image.LANCZOS)


def main():
    master = build_icon(1024)

    png_path = os.path.join(ASSETS, "app_icon.png")
    master.resize((256, 256), Image.LANCZOS).save(png_path, "PNG")
    master.resize((512, 512), Image.LANCZOS).save(
        os.path.join(ASSETS, "app_icon@2x.png"), "PNG")

    ico_path = os.path.join(ASSETS, "app_icon.ico")
    master.resize((256, 256), Image.LANCZOS).save(
        ico_path, format="ICO", sizes=[(s, s) for s in ICO_SIZES])

    empty_path = os.path.join(ASSETS, "empty_state.png")
    build_empty_state().save(empty_path, "PNG")

    # 尺寸校验
    with Image.open(ico_path) as ico:
        print("ico sizes:", sorted(ico.info.get("sizes", [])))
    for p in (png_path, ico_path, empty_path):
        print(os.path.basename(p), os.path.getsize(p), "bytes")


if __name__ == "__main__":
    main()

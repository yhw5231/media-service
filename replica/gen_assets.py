"""生成 UI 占位图（头像 / 封面），避免后台出现破图。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PIL import Image, ImageDraw, ImageFont

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "assets")
os.makedirs(os.path.join(OUT, "avatar"), exist_ok=True)
os.makedirs(os.path.join(OUT, "cover"), exist_ok=True)

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
]


def font(size: int):
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


COLORS = [
    ((79, 140, 255), (24, 63, 148)),
    ((34, 197, 94), (16, 94, 55)),
    ((245, 165, 36), (122, 74, 10)),
    ((168, 85, 247), (74, 30, 120)),
    ((236, 72, 153), (116, 27, 74)),
    ((56, 189, 248), (12, 74, 110)),
]


def gradient(size, c1, c2):
    w, h = size
    img = Image.new("RGB", size)
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(h - 1, 1)
        d.line([(0, y), (w, y)], fill=tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3)))
    return img


def avatar(idx: int, text: str):
    img = gradient((128, 128), *COLORS[idx % len(COLORS)])
    d = ImageDraw.Draw(img)
    f = font(56)
    tw = d.textlength(text, font=f)
    d.text(((128 - tw) / 2, 30), text, font=f, fill=(255, 255, 255))
    img = img.resize((96, 96))
    img.save(os.path.join(OUT, "avatar", f"{idx}.png"))


COVERS = {
    "mzc00200x9k2q7f": "繁花",
    "mzc00200a8k2q1e": "三体",
    "mzc00200c1k2q9a": "漫长的季节",
    "r4102i95xzo": "新闻联播",
    "b0015yzw8ab": "地球脉动 III",
    "u0026ff4qk3m": "庆余年 第二季",
    "v0034grsdx1": "脱口秀大会",
    "o0045jh23kd": "斗罗大陆",
}


def cover(vid: str, title: str, idx: int):
    w, h = 360, 200
    img = gradient((w, h), *COLORS[idx % len(COLORS)])
    d = ImageDraw.Draw(img)
    f = font(34)
    tw = d.textlength(title, font=f)
    d.text(((w - tw) / 2, h / 2 - 24), title, font=f, fill=(255, 255, 255))
    f2 = font(16)
    d.text((16, h - 34), "腾讯视频 · 复刻演示", font=f2, fill=(235, 240, 255))
    img.save(os.path.join(OUT, "cover", f"{vid}.jpg"), quality=88)


for i in range(1, 7):
    avatar(i, ["深", "L", "追", "王", "腾", "视"][i - 1])

for i, (vid, title) in enumerate(COVERS.items()):
    cover(vid, title, i)

print("assets written to", OUT)

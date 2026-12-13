# -*- coding: utf-8 -*-
"""预渲染开场动画帧。

为什么改成预渲染
----------------
之前是 Tk Canvas 每帧现画。问题：
  ① Canvas 没有 alpha、渐变、模糊，星门只能画成线条图
  ② 每帧要画几百个图元，30fps 下 CPU 占用明显
  ③ Tk 的渲染在不同 DPI 下表现不一致

现在改成：PIL 离线画好 N 帧 PNG，启动时 Tk 只负责贴图。
好处：
  ① 能用真渐变、真高斯模糊、真发光
  ② 播放时只做 drawImage，几乎不占 CPU
  ③ 可以慢慢渲染，质量高

帧怎么组织
----------
    splash_frames/index.json      帧数、尺寸、每帧间隔
    splash_frames/f000.png ...   帧序列

分辨率
------
1080P（1920×1080）。播放时按窗口缩放，downscale 后更锐利。

时长与节奏
----------
    90 帧 × 40ms ≈ 3.6 秒

比原来（2 秒）长，各元素的出场时间重新排过：

    0.0 - 0.5s   背景渐亮，星点浮现
    0.3 - 1.4s   HUD 四角框从外向内生长
    0.5 - 2.0s   地球从模糊到清晰 + 外圈轨道展开
    1.2 - 2.4s   标题逐字（整体）淡入 + 光晕从弱到强
    1.9 - 2.6s   分割线从中心向两边展开
    2.3 - 3.0s   「内测阶段」淡入
    2.8 - 3.6s   底部加载条启动，整体轻微「呼吸」
    最后 0.3s    所有元素稳定，准备切到主界面

用法
----
    python -m wanxiangge.splash_render          # 渲染（已存在则跳过）
    python -m wanxiangge.splash_render --force   # 强制重渲
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except ImportError:                                    # pragma: no cover
    Image = None

# 渲染尺寸。
#
# 历史：试过 1920×1080，播放时帧间隔 40ms 跑不满（解码 25 + 缩放 20 +
# 转换 10 = 55ms）。降到 1600×900 后降到 25ms，能跑 25fps。
#
# 现在提到 50fps（帧间隔 20ms），1600×900 下「解码+转换」约 20ms 刚好卡线，
# 所以播放端改成：
#     ① 后台线程预先把每帧转成 PhotoImage，主线程只做 itemconfig（<1ms）
#     ② 窗口接近渲染尺寸时直出，不缩放
# 这样 50fps 才稳。
RW, RH = 1600, 900
FRAMES = 180                   # 180 帧
FRAME_MS = 20                  # 每帧 20ms → 总约 3.6 秒（50fps）

# ---- 配色：暖米白 + 琥珀（方案 B）----
# 不用蓝色。深底是近黑带一点紫，主体是暖米白，
# 中央能量是亮琥珀。整体偏暖，像旧式仪表盘的配色。
BG_TOP = (14, 12, 18)          # 近黑带紫
BG_MID = (22, 18, 26)          # 稍亮
BG_BOT = (9, 8, 12)            # 更暗
BODY = (238, 231, 220)         # 主体：暖米白
ACCENT = (245, 178, 86)        # 中央：亮琥珀
ACCENT_D = (150, 100, 45)      # 暗淡的琥珀（线条）
BODY_D = (110, 104, 96)        # 暗淡的米白（次要线条）
DIM = (48, 42, 40)             # 极暗
TITLE = (240, 236, 230)        # 标题：接近主体色
SUB = (140, 132, 122)          # 副标题
LINE = (58, 50, 44)            # 分割线


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def lerp(c1, c2, k):
    k = max(0.0, min(1.0, k))
    return tuple(int(c1[i] + (c2[i] - c1[i]) * k) for i in range(3))


def hex_pts(cx, cy, r):
    """尖角朝上的六边形顶点。"""
    return [(cx + math.cos(math.radians(-90 + i * 60)) * r,
             cy + math.sin(math.radians(-90 + i * 60)) * r)
            for i in range(6)]



def font(size, bold=False):
    """找一个能显示中文的字体。找不到就用默认。"""
    cands = [
        (r'C:\Windows\Fonts\msyhbd.ttc', True),
        (r'C:\Windows\Fonts\msyh.ttc', False),
        (r'C:\Windows\Fonts\simhei.ttf', True),
    ]
    for path, _b in cands:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default()
    except Exception:
        return None


def mono_font(size):
    for p in (r'C:\Windows\Fonts\consola.ttf', r'C:\Windows\Fonts\cour.ttf'):
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return font(size)


def text_size(draw, text, f):
    try:
        b = draw.textbbox((0, 0), text, font=f)
        return b[2] - b[0], b[3] - b[1]
    except Exception:
        return len(text) * 8, 12


# ---------------------------------------------------------------------------
# 各层绘制
# ---------------------------------------------------------------------------
def draw_background(img, draw, t):
    """竖向渐变底 + 星点。

    **不要用逐像素赋值**：1920×1080 下逐像素要 0.26 秒/帧，
    90 帧就是 23 秒。改用画横线，一条线一行，快 10 倍以上。

    入场动画：前 0.5 秒背景从全黑渐亮，星点也同期浮现。
    """
    # 入场：0 → 0.5 秒，背景亮度 0 → 1
    appear = min(1.0, t / 0.5)
    appear = appear * appear * (3 - 2 * appear)     # smoothstep
    dark = (0, 0, 0)

    for y in range(RH):
        f = y / RH
        # 上→中→下
        if f < 0.5:
            c = lerp(BG_TOP, BG_MID, f * 2)
        else:
            c = lerp(BG_MID, BG_BOT, (f - 0.5) * 2)
        if appear < 1.0:
            c = lerp(dark, c, appear)
        draw.line([(0, y), (RW, y)], fill=c)

    # 星点：固定种子，位置稳定
    import random
    rnd = random.Random(20261108)

    # ---- 星点按「深度」分三层，做景深 ----
    #
    # 真实镜头里，焦点之外的物体会糊。这里给星点也分远近：
    #   远层：小、暗、慢、画在模糊层上（散焦）
    #   中层：略大、中等亮度、轻微模糊
    #   近层：最大、最亮、最快、完全清晰
    #
    # 三层分开画，最后各自叠不同强度的模糊层，就有纵深了。
    star_in = max(0.0, min(1.0, (t - 0.2) / 0.6))
    if star_in > 0.01:
        layers = [
            # (数量, 半径范围, 像素/秒, 亮度系数, 模糊半径)
            (150, (1, 2), 4.0, 0.55, 2.2),      # 远
            (100, (1, 2), 9.0, 0.80, 0.8),      # 中
            (45, (2, 3), 18.0, 1.00, 0.0),      # 近
        ]
        for count, (rmin, rmax), speed, gain, blur in layers:
            if blur > 0:
                layer = Image.new('RGBA', (RW, RH), (0, 0, 0, 0))
                ld = ImageDraw.Draw(layer)
            else:
                layer = None
                ld = draw
            for _ in range(count):
                x = rnd.random() * RW
                y = rnd.random() * RH
                r = rnd.randint(rmin, rmax)
                phase = rnd.random() * 6.28
                a = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * 3.0 + phase))
                a *= star_in * gain
                x = (x - t * speed) % RW
                if a <= 0.02:
                    continue
                c = lerp((22, 18, 22), (235, 225, 210), min(1.0, a))
                if layer is not None:
                    ld.ellipse([x - r, y - r, x + r, y + r],
                               fill=c + (int(255 * min(1.0, a)),))
                else:
                    ld.ellipse([x - r, y - r, x + r, y + r], fill=c)
            if layer is not None:
                img.alpha_composite(layer.filter(
                    ImageFilter.GaussianBlur(blur)))


def draw_globe(size, rot=0.0, body=BODY, accent=ACCENT):
    """画一个点线网格地球。返回正方形 RGBA。

    结构：
        纬线 + 经线（只画正面 z>0 的部分）
        赤道加亮
        外圈琥珀色光环
        几个琥珀高光点（像城市灯火）

    超采样 3 倍再缩回来，线条才平滑——直接在小尺寸上画会有锯齿。
    """
    SS = 3
    W = size * SS
    img = Image.new('RGBA', (W, W), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx = cy = W / 2
    R = W * 0.395
    lw = max(1, int(W * 0.006))

    def proj(lat, lon):
        la = math.radians(lat)
        lo = math.radians(lon + rot)
        z = math.cos(la) * math.cos(lo)
        return (cx + R * math.cos(la) * math.sin(lo),
                cy - R * math.sin(la), z)

    def polyline(pts, col, w):
        seg = []
        for q in pts:
            if q is None:
                if len(seg) > 1:
                    d.line(seg, fill=col, width=w)
                seg = []
            else:
                seg.append(q)
        if len(seg) > 1:
            d.line(seg, fill=col, width=w)

    # 纬线
    for lat in range(-60, 61, 20):
        pts = []
        for lon in range(-180, 181, 2):
            x, y, z = proj(lat, lon)
            pts.append((x, y) if z > 0.02 else None)
        a = 0.30 + 0.55 * abs(math.cos(math.radians(lat)))
        polyline(pts, body + (int(255 * min(0.95, a)),), lw)

    # 经线
    for lon in range(0, 360, 30):
        pts = []
        for lat in range(-88, 89, 2):
            x, y, z = proj(lat, lon)
            pts.append((x, y) if z > 0.02 else None)
        polyline(pts, body + (150,), lw)

    # 赤道
    pts = []
    for lon in range(-180, 181, 2):
        x, y, z = proj(0, lon)
        pts.append((x, y) if z > 0.02 else None)
    polyline(pts, (255, 248, 238, 235), int(lw * 1.6))

    # 外圈光环
    d.ellipse([cx - R, cy - R, cx + R, cy + R], outline=accent + (170,),
              width=max(1, int(W * 0.007)))

    # 高光点
    for lat, lon in ((32, 40), (-18, 72), (55, -25)):
        x, y, z = proj(lat, lon)
        if z > 0.2:
            r = W * 0.011
            d.ellipse([x - r, y - r, x + r, y + r],
                      fill=accent + (int(240 * z),))

    return img.resize((size, size), Image.LANCZOS)


def draw_icon_layer(t, bright=1.0):
    """画中央地球，带自转、呼吸和景深光影。

    返回一张和画面等大的 RGBA。
    """
    layer = Image.new('RGBA', (RW, RH), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    cx, cy = RW * 0.275, RH * 0.50
    size = min(RH * 0.52, RW * 0.34)

    # 呼吸：0.97 ~ 1.03
    pulse = 0.5 + 0.5 * math.sin(t * 2.4)
    scale = 0.97 + 0.06 * pulse

    # ---- 入场：0.5s 开始，2.0s 完成 ----
    # progress 从 0 到 1，用它控制「从大缩小 + 从模糊变清晰」
    gp = max(0.0, min(1.0, (t - 0.5) / 1.5))
    gp_e = 1 - (1 - gp) ** 3                       # ease-out
    enter_scale = 1.18 - 0.18 * gp_e              # 1.18 → 1.0，像从远处推近

    # 外圈同心圆（轨道感）：依次展开，每圈晚 0.25 秒
    R = size * 0.5
    for i, (k, alpha) in enumerate(((1.42, 45), (1.22, 78), (1.06, 115))):
        # 第 i 圈：0.6 + i*0.25 开始，0.5 秒内展开
        rp = max(0.0, min(1.0, (t - 0.6 - i * 0.25) / 0.5))
        if rp <= 0:
            continue
        rp = rp * rp * (3 - 2 * rp)                # smoothstep
        rr = R * k * scale * enter_scale
        # 半径从 0 长到目标值
        grow = rr * rp
        aa = int(alpha * bright * rp)
        if aa > 2:
            d.ellipse([cx - grow, cy - grow, cx + grow, cy + grow],
                      outline=ACCENT_D + (aa,), width=2)

    # 地球本体：自转角度随时间线性增长
    rot = t * 42.0
    gsize = max(8, int(size * scale * enter_scale))
    globe = draw_globe(gsize, rot)

    # 入场时先糊后清：模糊半径从 10 降到 0
    if gp < 0.99:
        blur_r = (1 - gp_e) * 10
        if blur_r > 0.3:
            globe = globe.filter(ImageFilter.GaussianBlur(blur_r))

    ix = int(cx - globe.width / 2)
    iy = int(cy - globe.height / 2)
    layer.paste(globe, (ix, iy), globe)

    return layer



def composite_icon(img, t, bright):
    """把地球贴上去。**五层景深**叠加：

        层  模糊半径   作用              像什么
        ─────────────────────────────────────────
        ①   48px      极远弥散光        大气层外的辉光
        ②   20px      远景晕           焦外的光斑
        ③    7px      中景晕           贴着主体的柔光
        ④    0        主体              焦点所在，最清晰
        ⑤    2px      亮部提亮          高光溢出的感觉

    为什么要这么多层
    ----------------
    真实镜头是连续焦外的，只有一层模糊看起来像「加了个白边」。
    多层不同半径叠起来，亮度按距离衰减，才有从实到虚的过渡。

    每层还乘一个随时间的系数（越远期越暗），让呼吸感更自然。
    """
    layer = draw_icon_layer(t, bright)
    if bright < 0.02:
        return

    # 呼吸：随时间轻微起伏，让光晕不是死的
    breathe = 0.85 + 0.15 * math.sin(t * 1.8)

    # ① 极远弥散光：大范围、很淡、偏暖
    far = layer.filter(ImageFilter.GaussianBlur(48))
    if bright > 0.25:
        img.alpha_composite(_dim(far, 0.55 * breathe * bright))

    # ② 远景晕
    mid_far = layer.filter(ImageFilter.GaussianBlur(20))
    img.alpha_composite(_dim(mid_far, 0.70 * breathe * bright))

    # ③ 中景晕
    mid = layer.filter(ImageFilter.GaussianBlur(7))
    img.alpha_composite(_dim(mid, 0.85 * bright))

    # ④ 主体：完全清晰
    img.alpha_composite(layer)

    # ⑤ 亮部提亮：轻微模糊后叠加，模拟高光溢出
    tight = layer.filter(ImageFilter.GaussianBlur(2))
    img.alpha_composite(_dim(tight, 0.45 * bright))


def _dim(layer, k):
    """把一层的 alpha 按 k 缩放（k<1 变淡）。"""
    k = max(0.0, min(1.0, k))
    if k >= 0.999:
        return layer
    r, g, b, a = layer.split()
    a = a.point(lambda v: int(v * k))
    return Image.merge('RGBA', (r, g, b, a))


def draw_hud(img, d, t):
    """四角 HUD 括号 + 顶部刻度。

    入场节奏：
        0.3s 开始，1.4s 完成 —— 线条从角上**向外**生长
        顶部刻度尺晚 0.2 秒出现
        左下、右下角的文字最后浮现
    """
    # 主括号：0.3 → 1.4 秒
    gp = max(0.0, min(1.0, (t - 0.3) / 1.1))
    gp = gp * gp * (3 - 2 * gp)                    # smoothstep
    if gp <= 0:
        return

    m = 48
    L = 76 * gp
    w = 2
    # 透明度也随生长提高：刚出来时淡，长满了才实
    alpha = int(255 * (0.35 + 0.65 * gp))
    col = ACCENT_D + (alpha,)

    segs = [
        [(m, m), (m + L, m)], [(m, m), (m, m + L)],
        [(RW - m, m), (RW - m - L, m)], [(RW - m, m), (RW - m, m + L)],
        [(m, RH - m), (m + L, RH - m)], [(m, RH - m), (m, RH - m - L)],
        [(RW - m, RH - m), (RW - m - L, RH - m)],
        [(RW - m, RH - m), (RW - m, RH - m - L)],
    ]
    for p0, p1 in segs:
        d.line([tuple(p0), tuple(p1)], fill=col, width=w)

    # 顶部刻度尺：0.5 → 1.2 秒
    tp = max(0.0, min(1.0, (t - 0.5) / 0.7))
    if tp > 0:
        for i in range(-11, 12):
            # 从中心往两边依次出现
            reach = max(0.0, min(1.0, tp * 11 - abs(i)))
            if reach <= 0:
                continue
            x = RW / 2 + i * 30
            hh = (13 if i % 3 == 0 else 7) * reach
            a = int(255 * reach)
            d.line([(x, m), (x, m + hh)],
                   fill=(ACCENT if i % 3 == 0 else ACCENT_D) + (a,), width=1)

    # 角标文字：1.0 → 1.5 秒淡入
    lp = max(0.0, min(1.0, (t - 1.0) / 0.5))
    if lp > 0:
        a = int(255 * lp)
        f = mono_font(20)
        d.text((m + 8, m + 24), 'SYS  //  ONLINE', font=f,
               fill=ACCENT_D + (a,))
        d.text((RW - m - 8, m + 24), 'v0.2.0  ALPHA', font=f,
               fill=ACCENT_D + (a,), anchor='ra')


def draw_title(img, d, t):
    """标题 + 分割线 + 阶段标记。

    文案固定为：
        玄镜 · 智能管理系统
          「内测阶段」

    字号按可用宽度实测反推，不估算——中文全角宽度估不准，
    估错就会伸到图标上去。

    入场节奏（总时长 3.6 秒）：
        1.2 - 2.4s  标题淡入，同时从 88% 长到 100% 字号
        1.9 - 2.6s  分割线从中心向两侧展开
        2.3 - 3.0s  「内测阶段」淡入
    """
    cx = RW * 0.715
    cy = RH * 0.47

    TITLE_TEXT = '玄镜 · 智能管理系统'
    STAGE_TEXT = '「内测阶段」'

    # ---- 标题：1.2s 开始，2.4s 完成 ----
    tp = max(0.0, min(1.0, (t - 1.2) / 1.2))
    ease = 1 - (1 - tp) ** 3                       # ease-out

    # 可用宽度：中心到右边界留 60px，再 ×2（anchor='mm' 是居中）
    avail = max(200, (RW - 60 - cx) * 2)

    size = 20
    for s in range(120, 18, -2):
        f = font(s, bold=True)
        tw, _ = text_size(d, TITLE_TEXT, f)
        if tw <= avail:
            size = s
            break

    # 展开：字号从 88% 长到 100%，位置从略低升上来
    size = max(18, int(size * (0.88 + 0.12 * ease)))
    f_title = font(size, bold=True)
    ty = cy - 24 * (1 - ease)

    if tp > 0:
        # 标题发光：透明度随进度升，模糊层单独叠
        txt = Image.new('RGBA', (RW, RH), (0, 0, 0, 0))
        td = ImageDraw.Draw(txt)
        alpha = int(255 * ease)
        td.text((cx, ty), TITLE_TEXT, font=f_title, fill=TITLE + (alpha,),
                anchor='mm')
        # 光晕强度从 0 到 1，模糊半径也跟着变大（越来越「亮」）
        if ease > 0.15:
            glow_r = 8 + 12 * ease
            img.alpha_composite(txt.filter(ImageFilter.GaussianBlur(glow_r)))
        img.alpha_composite(txt)

    # ---- 分割线：1.9s 开始，2.6s 完成 ----
    lp = max(0.0, min(1.0, (t - 1.9) / 0.7))
    if lp > 0:
        lpe = 1 - (1 - lp) ** 3
        tw, _ = text_size(d, TITLE_TEXT, f_title)
        span = (tw / 2) * lpe
        ly = ty + size * 0.86
        a = int(255 * lpe)
        if span > 4:
            d.line([(cx - span, ly), (cx + span, ly)],
                   fill=LINE + (a,), width=1)
            hot = min(90, span * 0.35)
            d.line([(cx - hot, ly), (cx + hot, ly)],
                   fill=ACCENT + (a,), width=2)
            # 两端的菱形端点
            for sx in (-1, 1):
                px = cx + sx * span
                d.polygon([(px, ly - 5), (px + 5, ly), (px, ly + 5),
                           (px - 5, ly)], fill=ACCENT + (a,))
    else:
        ly = ty + size * 0.86

    # ---- 「内测阶段」：2.3s 开始，3.0s 完成 ----
    sp = max(0.0, min(1.0, (t - 2.3) / 0.7))
    if sp > 0:
        spe = 1 - (1 - sp) ** 3
        f_stage = font(max(18, int(size * 0.34)))
        stage_y = ly + size * 0.62
        a = int(255 * spe)
        d.text((cx, stage_y), STAGE_TEXT, font=f_stage,
               fill=SUB + (a,), anchor='mm')


def draw_loader(img, d, t):
    """底部不确定型进度条。

    位置跟标题区对齐（cx = RW*0.715），放在「内测阶段」下面一截，
    别压到文字。

    入场：2.8s 开始淡入，3.2s 完整。前面都放着，不抢戏。
    """
    lp = max(0.0, min(1.0, (t - 2.8) / 0.4))
    if lp <= 0:
        return
    a = int(255 * lp)

    cx = RW * 0.715
    by = RH * 0.47 + 240
    bw = 300
    x0 = cx - bw / 2

    # 底槽
    d.line([(x0, by), (x0 + bw, by)], fill=(42, 36, 32, a), width=3)

    # 来回扫的亮段
    pos = (t * 0.55) % 1.0
    p = 1 - abs(pos * 2 - 1)
    seg = 100
    sx = x0 + (bw - seg) * p
    d.line([(sx, by), (sx + seg, by)], fill=ACCENT + (a,), width=3)

    # 两端短刻度
    for dx in (0, bw):
        d.line([(x0 + dx, by - 8), (x0 + dx, by + 8)],
               fill=ACCENT_D + (a,), width=1)

    # 三个点，依次亮
    for i in range(3):
        phase = (t * 2.2 + i * 0.6) % 3.0
        lit = 0.25 + 0.75 * max(0.0, 1 - abs(phase - 1))
        col = lerp((42, 36, 32), ACCENT, lit)
        px = cx - 34 + i * 34
        d.ellipse([px - 5, by + 40, px + 5, by + 50], fill=col + (a,))


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------
def render_one(i: int, total: int) -> 'Image.Image':
    """渲染第 i 帧。时间用「帧序号 × 帧间隔」算，跟播放严格对齐。

    出场顺序（时间轴，单位秒，总长 3.6）：
        0.0  背景开始渐亮
        0.2  星点浮现
        0.3  HUD 四角框开始向外生长
        0.5  地球开始推近（从大缩小 + 由糊变清）
        1.2  标题淡入
        1.9  分割线展开
        2.3  「内测阶段」淡入
        2.8  底部加载条出现
        3.6  结束
    """
    t = i * FRAME_MS / 1000.0

    img = Image.new('RGBA', (RW, RH), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    draw_background(img, d, t)

    # 地球整体亮度：0.5 → 1.0 秒淡入
    bright = min(1.0, max(0.0, (t - 0.5) / 0.5))
    composite_icon(img, t, bright)

    # ---- HUD：画在独立层上，轻微模糊后叠加 ----
    # 四角框在「远处」，不该和标题一样锐利。
    # 1.2px 模糊刚好让它退后一层，又不会糊成一团。
    hud_layer = Image.new('RGBA', (RW, RH), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hud_layer)
    draw_hud(hud_layer, hd, t)
    img.alpha_composite(hud_layer.filter(ImageFilter.GaussianBlur(1.2)))

    draw_title(img, d, t)
    draw_loader(img, d, t)
    return img.convert('RGB')


def render_all(out_dir: Path, force: bool = False, verbose=print):
    if Image is None:
        verbose('没有 PIL，跳过预渲染')
        return False
    out_dir.mkdir(parents=True, exist_ok=True)
    index = out_dir / 'index.json'
    if index.exists() and not force:
        try:
            meta = json.loads(index.read_text('utf-8'))
            if meta.get('frames') and len(list(out_dir.glob('f*.png'))) >= meta['frames']:
                verbose(f'已经有 {meta["frames"]} 帧，跳过（--force 重渲）')
                return True
        except Exception:
            pass

    for old in out_dir.glob('f*.png'):
        try:
            old.unlink()
        except OSError:
            pass

    for i in range(FRAMES):
        img = render_one(i, FRAMES)
        img.save(out_dir / f'f{i:03d}.png', optimize=True)
        if verbose and (i % 12 == 0 or i == FRAMES - 1):
            verbose(f'  渲染 {i + 1}/{FRAMES}')

    index.write_text(json.dumps({
        'w': RW, 'h': RH, 'frames': FRAMES, 'frame_ms': FRAME_MS,
    }, ensure_ascii=False, indent=2), 'utf-8')
    verbose(f'完成：{out_dir}（{FRAMES} 帧，{FRAME_MS}ms/帧）')
    return True


def make_video(out_dir: Path, dst: Path, verbose=print) -> bool:
    """把帧序列编成 MP4。

    为什么用 ffmpeg 而不是 PIL 存 GIF：
        GIF 只有 256 色，这种渐变 + 光晕的画面会出明显色带；
        而且 50fps 的 GIF 文件巨大（几十 MB）。
        H.264 的 MP4 在这种内容上又小又干净。

    参数选择：
        -crf 18        视觉无损（范围 0-51，越小越清晰）
        -preset slow   压得慢但更小，离线生成不赶时间
        yuv420p        最大兼容性（浏览器、手机、微信都能播）
        +faststart     让文件可以边下边播
    """
    import shutil
    import subprocess

    ff = shutil.which('ffmpeg')
    if not ff:
        verbose('没装 ffmpeg，跳过视频生成')
        return False
    index = out_dir / 'index.json'
    if not index.exists():
        verbose('没有帧序列，无法生成视频')
        return False
    meta = json.loads(index.read_text('utf-8'))
    n = int(meta.get('frames') or 0)
    ms = int(meta.get('frame_ms') or 40)
    if n <= 0:
        return False

    fps = max(1, round(1000 / ms))
    cmd = [
        ff, '-y', '-hide_banner', '-loglevel', 'error',
        '-framerate', str(fps),
        '-i', str(out_dir / 'f%03d.png'),
        '-c:v', 'libx264',
        '-crf', '18',
        '-preset', 'slow',
        '-pix_fmt', 'yuv420p',
        '-movflags', '+faststart',
        str(dst),
    ]
    verbose(f'编码视频 {fps}fps …')
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=600)
    except Exception as exc:
        verbose(f'编码失败：{exc}')
        return False
    if r.returncode != 0:
        verbose('ffmpeg 报错：' + r.stderr.decode('utf-8', 'replace')[-500:])
        return False
    size_mb = dst.stat().st_size / 1024 / 1024
    verbose(f'视频已生成：{dst}（{size_mb:.1f} MB）')
    return True


def frames_dir() -> Path:
    return Path(__file__).resolve().parent / 'splash_frames'


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    force = '--force' in argv
    no_video = '--no-video' in argv
    d = frames_dir()
    ok = render_all(d, force=force)
    if ok and not no_video:
        # 视频放到项目根目录，方便直接双击打开
        dst = Path(__file__).resolve().parent.parent / '开场动画.mp4'
        make_video(d, dst)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())

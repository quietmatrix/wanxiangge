# -*- coding: utf-8 -*-
"""从参考图生成开场用的图标资源。

为什么这么做
------------
手写坐标画这个图标试了四版都不像——它是**负空间**设计，中间那些
深色缝的走向不对称，肉眼估算总差一点。

所以改成：直接读参考图的像素，取出白色区域的形状，
放大到高分辨率，再重新上色。

步骤
----
    ① 读参考图，取白色区域的掩码
    ② 从包围盒中心做洪水填充，分离出「中央倒三角」
    ③ 两层掩码用 LANCZOS 放大，得到平滑边缘
    ④ 上色：主体暖米白，倒三角琥珀

产出
----
    wanxiangge/splash_icon.png     512×512 RGBA

源图放哪
--------
    wanxiangge/assets/gate_icon_src.png
这是内部版自己用的素材，不随开源版发布。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
SRC = HERE / 'assets' / 'gate_icon_src.png'
OUT = HERE / 'splash_icon.png'

SIZE = 512

# 配色（跟 splash_render 保持一致）
BODY = (238, 231, 220)
ACCENT = (245, 178, 86)
SEAM = (14, 12, 18)          # 缝隙色：跟开场背景一致


def white_mask(img: Image.Image) -> np.ndarray:
    """取白色区域的布尔掩码。"""
    a = np.array(img.convert('RGB')).astype(int)
    return (a[:, :, 0] > 140) & (a[:, :, 1] > 140) & (a[:, :, 2] > 140)


def flood(mask: np.ndarray, seed: tuple[int, int]) -> np.ndarray:
    """四连通洪水填充，返回命中的区域布尔图。

    不用 scipy（环境里没有），用 numpy + 栈手写。图很小（~100×100），够快。
    """
    h, w = mask.shape
    out = np.zeros_like(mask, dtype=bool)
    sy, sx = seed
    if not (0 <= sy < h and 0 <= sx < w) or not mask[sy, sx]:
        return out
    stack = [(sy, sx)]
    out[sy, sx] = True
    while stack:
        y, x = stack.pop()
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny, nx = y + dy, x + dx
            if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not out[ny, nx]:
                out[ny, nx] = True
                stack.append((ny, nx))
    return out


def build() -> bool:
    if not SRC.exists():
        print(f'缺源图：{SRC}')
        return False

    src = Image.open(SRC)
    m = white_mask(src)
    ys, xs = np.where(m)
    if len(ys) == 0:
        print('参考图里没有白色像素')
        return False

    x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
    sub = m[y0:y1 + 1, x0:x1 + 1]           # 裁到包围盒
    h, w = sub.shape

    # ---- 分离中央倒三角 ----
    # 倒三角的顶点朝下，重心在包围盒中心偏上。
    # 从中心往上找几个候选点，取能填出「面积适中且居中」的那块。
    tri = None
    for fy in (0.44, 0.50, 0.56, 0.38):
        for fx in (0.50, 0.48, 0.52):
            sy, sx = int(h * fy), int(w * fx)
            if not sub[sy, sx]:
                continue
            cand = flood(sub, (sy, sx))
            area = cand.sum()
            # 倒三角约占整体 12%~22%
            if 0.08 * sub.sum() < area < 0.30 * sub.sum():
                tri = cand
                break
        if tri is not None:
            break

    if tri is None:
        # 退化处理：找不到就当没有中三角，整体单色
        tri = np.zeros_like(sub)

    print(f'源图 {w}×{h}，白像素 {sub.sum()}，倒三角 {tri.sum()}')

    # ---- 放大：用连续的浮点掩码，边缘才平滑 ----
    def upscale(mask: np.ndarray) -> np.ndarray:
        """把布尔掩码放大到 SIZE×SIZE，返回 0~1 的浮点 alpha。

        先转成 8 位图再 LANCZOS，等比缩放到能装进方形画布的大小。
        """
        im = Image.fromarray((mask * 255).astype(np.uint8), mode='L')
        # 等比缩放到 SIZE 内，留 4% 边距
        pad = SIZE * 0.04
        inner = SIZE - pad * 2
        scale = min(inner / w, inner / h)
        nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
        im = im.resize((nw, nh), Image.LANCZOS)
        canvas = Image.new('L', (SIZE, SIZE), 0)
        canvas.paste(im, (int((SIZE - nw) / 2), int((SIZE - nh) / 2)))
        return np.array(canvas).astype(float) / 255.0

    a_full = upscale(sub)
    a_tri = upscale(tri)

    # ---- 深色底：把轮廓膨胀一圈 ----
    # 顶盖和主体之间的缝通往外部，不是封闭的洞，所以不能靠填洞。
    # 改用膨胀：把白色区域放大几像素，窄缝自然被填满。
    # 这样叠出来的效果是「深色缝隙 + 边缘一圈暗边」，跟参考图一致，
    # 也不会再让底下的光晕透出来。
    from PIL import ImageFilter
    grow = max(3, int(min(h, w) * 0.036)) | 1        # 必须是奇数
    grown = Image.fromarray((sub * 255).astype(np.uint8), 'L')
    grown = grown.filter(ImageFilter.MaxFilter(grow))
    a_dark = upscale(np.array(grown) > 128)
    print(f'深色底膨胀半径 {grow // 2}px')

    # ---- 合成 ----
    out = np.zeros((SIZE, SIZE, 4), dtype=np.uint8)
    # 底层：膨胀后的轮廓铺缝隙色
    for i in range(3):
        out[:, :, i] = SEAM[i]
    out[:, :, 3] = (a_dark * 255).astype(np.uint8)
    canvas = Image.fromarray(out, 'RGBA')

    # 中层：主体（暖米白）
    body_layer = np.zeros((SIZE, SIZE, 4), dtype=np.uint8)
    for i in range(3):
        body_layer[:, :, i] = BODY[i]
    body_layer[:, :, 3] = (a_full * 255).astype(np.uint8)
    canvas.alpha_composite(Image.fromarray(body_layer, 'RGBA'))

    # 顶层：倒三角（琥珀）
    tri_layer = np.zeros((SIZE, SIZE, 4), dtype=np.uint8)
    for i in range(3):
        tri_layer[:, :, i] = ACCENT[i]
    tri_layer[:, :, 3] = (a_tri * 255).astype(np.uint8)
    canvas.alpha_composite(Image.fromarray(tri_layer, 'RGBA'))

    canvas.save(OUT)
    print(f'已生成 {OUT}  ({SIZE}×{SIZE})')
    return True


if __name__ == '__main__':
    build()

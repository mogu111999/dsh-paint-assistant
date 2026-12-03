# -*- coding: utf-8 -*-
"""
paint-assistant · 画画助手（离线，只读你的导出图）

用法：
  python painter_helper.py gap    图.png            # 找漏色（透明缝隙 / 底色没填满）
  python painter_helper.py breaks 图.png            # 找线稿断口（悬空线头成对出现的地方）
  python painter_helper.py all    图.png            # 两个都跑
  可选参数：--min-area 30 --max-break 14 --out 目录

产物：在图片同目录生成 <名字>-gap.png / <名字>-breaks.png，另附 <名字>-report.json
依赖：numpy、Pillow（不用装别的）
"""

import argparse
import json
import os
import sys
import tempfile
from collections import deque

import numpy as np
from PIL import Image, ImageDraw


# ---------- 基础 ----------

def load(path):
    im = Image.open(path).convert("RGBA")
    return np.array(im), im.size


def save_annotated(base_rgb, marks, out_path, color=(230, 40, 40), label=None):
    """marks 支持三种写法：(cx, cy, r) / ("box", bbox) / 任意一种后面再跟一个颜色元组"""
    img = Image.fromarray(base_rgb, "RGB")
    d = ImageDraw.Draw(img)
    for m in marks:
        _c = color
        if isinstance(m[0], str) and m[0] == "box":
            b = m[1]
            if len(m) >= 3 and isinstance(m[2], tuple):
                _c = m[2]
            d.ellipse([b[0] - 3, b[1] - 3, b[2] + 3, b[3] + 3], outline=_c, width=4)
            continue
        if len(m) >= 4 and isinstance(m[3], tuple):
            cx, cy, r, _c = m
        else:
            cx, cy, r = m[0], m[1], m[2]
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=_c, width=4)
    if label:
        d.rectangle([0, 0, 8 + 11 * len(label), 26], fill=(255, 255, 255))
        d.text((6, 6), label, fill=color)
    img.save(out_path)
    return out_path


def detect_bg_color(rgb, alpha, ring=12):
    """从画面四周取一圈像素，取中位色作为背景色。返回 (r,g,b) 或 None。"""
    import numpy as _np
    h, w = alpha.shape
    if h < ring * 3 or w < ring * 3:
        return None
    edges = _np.concatenate([
        rgb[0:ring, :, :].reshape(-1, 3),
        rgb[h - ring:h, :, :].reshape(-1, 3),
        rgb[:, 0:ring, :].reshape(-1, 3),
        rgb[:, w - ring:w, :].reshape(-1, 3),
    ])
    a = _np.concatenate([
        alpha[0:ring, :].reshape(-1), alpha[h - ring:h, :].reshape(-1),
        alpha[:, 0:ring].reshape(-1), alpha[:, w - ring:w].reshape(-1),
    ])
    keep = a > 16
    if keep.sum() < 100:
        return None
    med = _np.median(edges[keep], axis=0)
    return tuple(int(v) for v in med)


def strip_bg(rgba, bg, tol=12):
    """把接近背景色的像素视作透明，返回新的 alpha（uint8）。"""
    import numpy as _np
    rgb = rgba[..., :3].astype(_np.int16)
    alpha = rgba[..., 3].copy()
    if bg is None:
        return alpha
    b = _np.array(bg, dtype=_np.int16)
    d = _np.abs(rgb - b).max(axis=2)
    mask = (d <= tol) & (alpha > 0)
    alpha[mask] = 0
    return alpha


def flatten_to_white(alpha, rgb):
    """把透明底压到白底上，方便看圈"""
    a = (alpha.astype(np.float32) / 255.0)[..., None]
    out = rgb.astype(np.float32) * a + 255.0 * (1 - a)
    return np.clip(out, 0, 255).astype(np.uint8)


# ---------- 漏色 ----------

def flood_outside(opaque, max_iter=4000):
    """从边框向内漫水，得到「外部」区域。opaque 为 True 的地方不可通行。"""
    h, w = opaque.shape
    outside = np.zeros_like(opaque, dtype=bool)
    q = deque()

    for x in range(w):
        for y in (0, h - 1):
            if not opaque[y, x] and not outside[y, x]:
                outside[y, x] = True
                q.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if not opaque[y, x] and not outside[y, x]:
                outside[y, x] = True
                q.append((y, x))

    while q:
        y, x = q.popleft()
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny, nx = y + dy, x + dx
            if 0 <= ny < h and 0 <= nx < w and not opaque[ny, nx] and not outside[ny, nx]:
                outside[ny, nx] = True
                q.append((ny, nx))
    return outside


def label_regions(mask):
    """把 True 的连通块标出来，返回 [(面积, 外接框, 质心, 像素列表)]"""
    h, w = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    regions = []
    for y in range(h):
        for x in range(w):
            if not mask[y, x] or seen[y, x]:
                continue
            q = deque([(y, x)])
            seen[y, x] = True
            pts = []
            while q:
                cy, cx = q.popleft()
                pts.append((cy, cx))
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        ny, nx = cy + dy, cx + dx
                        if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                            seen[ny, nx] = True
                            q.append((ny, nx))
            ys = [p[0] for p in pts]
            xs = [p[1] for p in pts]
            bbox = (min(xs), min(ys), max(xs), max(ys))
            cy = sum(ys) / len(pts)
            cx = sum(xs) / len(pts)
            regions.append((len(pts), bbox, (cx, cy), np.asarray(pts, dtype=np.int32)))
    return regions


def erode8(mask, times=1):
    """8 邻域腐蚀，纯 numpy 实现"""
    out = mask.copy()
    for _ in range(times):
        e = out.copy()
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == 0 and dx == 0:
                    continue
                e &= np.roll(np.roll(out, dy, 0), dx, 1)
        out = e
    return out


def check_gap(path, outdir, min_area=30, max_area=3000, near_white_th=238, bg="auto", only_filled=True):
    rgba, (w, h) = load(path)
    rgb = rgba[..., :3]
    alpha = rgba[..., 3]
    # 不透明图（灰底/彩底）：取四边中位色当背景，把背景色剥成透明
    bg_color = None
    if bg == "auto" and (alpha <= 16).mean() < 0.02:
        bg_color = detect_bg_color(rgb, alpha)
        alpha = strip_bg(rgba, bg_color)
    elif isinstance(bg, tuple):
        bg_color = bg
        alpha = strip_bg(rgba, bg_color)
    opaque = alpha > 16

    outside = flood_outside(opaque)
    holes = (~opaque) & (~outside)           # 被线稿包住、却没填色的洞
    _regs_all = [r for r in label_regions(holes) if r[0] >= min_area]
    # 白色高光与深色线之间那圈抗锯齿过渡，会正好穿过底色值，被误当成洞：
    # 真漏色的外圈是线稿/暗色；若外圈里亮像素(比底色亮 40 以上)占得多，就当过渡带丢掉
    regions = []
    if bg_color is not None:
        _b = np.array(bg_color, dtype=np.int16)
        _bright = (rgb.astype(np.int16) - _b).max(axis=2) > 40
        _dil = np.zeros_like(_bright)
        for _dy in (-2, -1, 0, 1, 2):
            for _dx in (-2, -1, 0, 1, 2):
                _dil |= np.roll(np.roll(_bright, _dy, 0), _dx, 1)
        _holemask = np.zeros_like(_bright)
        for r in _regs_all:
            _pts = r[3]
            _holemask[_pts[:, 0], _pts[:, 1]] = True
        _ring = _dil & ~_holemask
        _ring_bright = _bright & _ring
        _regs_light = []
        for r in _regs_all:
            _pts = r[3]
            _near = _ring[_pts[:, 0], _pts[:, 1]]
            if not _near.any():
                regions.append(r)
                continue
            _ratio = _ring_bright[_pts[:, 0], _pts[:, 1]][_near].mean()
            if _ratio <= 0.25:
                regions.append(r)
            else:
                _regs_light.append(r)
    else:
        regions = _regs_all
        _regs_light = []

    # 只报「被填色包住」的洞：线稿里那一块本来就只画线、没打算填色（比如月牙、眉毛），
    # 它四周再往外是底色，不该算漏色。判据：洞往外扩 16px 的环里，底色占比过半就当线稿空腔丢掉。
    if only_filled and regions:
        if bg_color is not None:
            _bgish = (np.abs(rgb.astype(np.int16) - np.array(bg_color, dtype=np.int16)).max(axis=2) <= 20) | (~opaque)
        else:
            _bgish = ~opaque

        def _surrounded_by_fill(r):
            _pts = r[3]
            _m = np.zeros((h, w), dtype=bool)
            _m[_pts[:, 0], _pts[:, 1]] = True
            _d = _m.copy()
            for _ in range(16):
                _d[1:, :] |= _d[:-1, :]
                _d[:-1, :] |= _d[1:, :]
                _d[:, 1:] |= _d[:, :-1]
                _d[:, :-1] |= _d[:, 1:]
            _ann = _d & ~_m
            if not _ann.any():
                return False
            return float(_bgish[_ann].mean()) <= 0.5

        regions = [r for r in regions if _surrounded_by_fill(r)]

    # 另一种漏色：已经上底色，但留了接近纯白的窄缝（在白底上看不出，导出到深色底就露）
    # 判据：白块很薄（腐蚀一次就消失）＋ 紧挨着深色线稿
    if bg_color is not None:
        b = np.array(bg_color, dtype=np.int16)
        # 背景色本身（灰底/彩底）也算"没填"，细缝用背景色判
        whiteish = (np.abs(rgb.astype(np.int16) - b).max(axis=2) <= 20)
    else:
        whiteish = (rgb[..., 0] > near_white_th) & (rgb[..., 1] > near_white_th) & (rgb[..., 2] > near_white_th) & opaque
    lum = rgb.astype(np.float32) @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    # 两边夹着细缝的「线」不一定是黑的：只要不是背景色就算
    dark = opaque & ~whiteish if bg_color is not None else ((lum < 150) & opaque)
    # 细缝：背景色像素的两侧（水平或垂直，10px 内）都有深色线
    def _or_shift(mask, rng, axis):
        out = np.zeros_like(mask)
        for k in rng:
            if axis == "x":
                out |= np.roll(mask, k, 1) | np.roll(mask, -k, 1)
            else:
                out |= np.roll(mask, k, 0) | np.roll(mask, -k, 0)
        return out
    rng = range(2, 11)
    L = np.zeros_like(dark); R = np.zeros_like(dark)
    U = np.zeros_like(dark); D = np.zeros_like(dark)
    for k in rng:
        L |= np.roll(dark, k, 1)
        R |= np.roll(dark, -k, 1)
        U |= np.roll(dark, k, 0)
        D |= np.roll(dark, -k, 0)
    both = ((L & R) | (U & D)) & whiteish & (~dark)
    cand = both
    def _thin(r):
        _a, _b = r[0], r[1]
        _len = max(_b[2] - _b[0] + 1, _b[3] - _b[1] + 1)
        return _len >= 30 and _a / max(1, _len) <= 2.0
    wregions = [r for r in label_regions(cand) if min_area <= r[0] <= max_area and _thin(r)]

    # 第三种：填色没压满，边上留了一圈半透明的「浅带」（宽度 1–3px，颜色比周围浅）
    from PIL import ImageFilter as _IF
    _img = Image.fromarray(rgb.astype(np.uint8))
    _med = np.array(_img.filter(_IF.MedianFilter(9)).convert("L")).astype(np.float32)
    _light = (lum > _med + 18) & opaque
    if bg_color is not None:
        _light &= (np.abs(rgb.astype(np.int16) - np.array(bg_color, dtype=np.int16)).max(axis=2) > 25)
    _regs = []
    # 另一种「缝」：填色没压满，边上留下一圈发白的窄带（颜色不是更亮，而是更「灰白」）
    from PIL import ImageFilter as _IF2
    _whiten = rgb.min(axis=2).astype(np.float32)
    _medw = np.array(Image.fromarray(_whiten.astype(np.uint8)).filter(_IF2.MedianFilter(9))).astype(np.float32)
    _wash = (_whiten > _medw + 22) & opaque
    if bg_color is not None:
        _wash &= (np.abs(rgb.astype(np.int16) - np.array(bg_color, dtype=np.int16)).max(axis=2) > 25)
    _wd = _wash.copy()
    for _dy in (-1, 0, 1):
        for _dx in (-1, 0, 1):
            _wd |= np.roll(np.roll(_wash, _dy, 0), _dx, 1)
    for _a, _b, _c, _l in label_regions(_wd.astype(np.uint8)):
        _w = _b[2] - _b[0] + 1
        _h = _b[3] - _b[1] + 1
        _fill = _a / max(1, _w * _h)
        _len = max(_w, _h)
        _ring_like = _fill < 0.06 and 0.6 <= (_w / max(1, _h)) <= 1.7
        _w_eff = _a / max(1, (4 * _len if _ring_like else _len))
        if _a >= min_area and _fill < 0.25 and _len >= 50 and _w_eff <= 2.2:
            _regs.append((_a, _b, _c, _l))

    for _a, _b, _c, _l in label_regions(_light.astype(np.uint8)):
        _w = _b[2] - _b[0] + 1
        _h = _b[3] - _b[1] + 1
        _fill = _a / max(1, _w * _h)
        _len = max(_w, _h)
        _width = _a / max(1, _len)
        _ys = [q[0] for q in _l]
        _xs = [q[1] for q in _l]
        _lum = float(lum[_ys, _xs].mean()) if _ys else 255
        # 闭合的浅色「环」（填色没压满一圈）周长大约是 4×边长，按周长算宽度才不会把它当太宽
        _ring_like = _fill < 0.06 and 0.6 <= (_w / max(1, _h)) <= 1.7
        _w_eff = _a / max(1, (4 * _len if _ring_like else _len))
        if _a >= min_area and _fill < 0.25 and _len >= 50 and _w_eff <= 2.0 and _lum < 225:
            _regs.append((_a, _b, _c, _l))

    # 真缝两侧是同一块颜色；两侧颜色差得多，说明是两块不同填色的交界，不算漏
    def _sides_same(r):
        _b = r[1]
        _x1, _y1, _x2, _y2 = _b
        _pad = 6
        _h, _w = rgb.shape[:2]
        _xa, _xb = max(0, _x1 - _pad), min(_w, _x2 + 1 + _pad)
        _ya, _yb = max(0, _y1 - _pad), min(_h, _y2 + 1 + _pad)
        _patch = rgb[_ya:_yb, _xa:_xb].astype(np.int16)
        if _patch.size == 0:
            return True
        _m = np.zeros(_patch.shape[:2], dtype=bool)
        _m[max(0, _y1 - _ya):min(_yb - _ya, _y2 - _ya + 1),
           max(0, _x1 - _xa):min(_xb - _xa, _x2 - _xa + 1)] = True
        _inner = _patch[_m]
        _outer = _patch[~_m]
        if _inner.size == 0 or _outer.size == 0:
            return True
        _ci = np.median(_inner.reshape(-1, 3), axis=0)
        _co = np.median(_outer.reshape(-1, 3), axis=0)
        return float(np.abs(_ci - _co).max()) <= 40

    wregions = [w for w in wregions if _sides_same(w)]
    def _ringish(r):
        _b = r[1]
        _w = _b[2] - _b[0] + 1
        _h = _b[3] - _b[1] + 1
        return r[0] / max(1, _w * _h) < 0.06

    # 环状浅边两侧天生不同色（圈内是填色、圈外也是填色，环自己是浅的），不能套「两侧同色」这条
    _regs = [w for w in _regs if _ringish(w) or _sides_same(w)]

    # 去掉重复：细缝的框若和某个封闭洞重叠，只留洞那一条
    def _overlap(a, b):
        return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])
    wregions = [w for w in wregions if not any(_overlap(w[1], h[1]) for h in regions)]

    YELLOW = (230, 170, 40)
    marks = []
    for area, bbox, (cx, cy), _ in _regs:
        marks.append(('box', bbox, YELLOW))
    for area, bbox, (cx, cy), _ in _regs_light:
        r = max(10, min(40, max(bbox[2] - bbox[0], bbox[3] - bbox[1]) / 2 + 6))
        marks.append((cx, cy, r, YELLOW))
    for area, bbox, (cx, cy), _ in regions + wregions:
        r = max(12, min(60, max(bbox[2] - bbox[0], bbox[3] - bbox[1]) / 2 + 8))
        marks.append((cx, cy, r))

    out_img = os.path.join(outdir, os.path.splitext(os.path.basename(path))[0] + "-gap.png")
    save_annotated(flatten_to_white(alpha, rgb), marks, out_img, label=f"gap: {len(marks)}")

    report = {
        "file": path,
        "transparent_holes": len(regions),
        "white_gaps": len(wregions),
        "light_seams": len(_regs) + len(_regs_light),
        "total": len(regions) + len(wregions) + len(_regs) + len(_regs_light),
        "items": [
            {"kind": "transparent", "area": r[0], "bbox": list(r[1])}
            for r in regions
        ] + [
            {"kind": "white", "area": r[0], "bbox": list(r[1])}
            for r in wregions
        ] + [
            {"kind": "seam", "area": r[0], "bbox": list(r[1]), "center": [round(r[2][0], 1), round(r[2][1], 1)]}
            for r in _regs + _regs_light
        ],
        "out": out_img,
    }
    return report


# ---------- 线稿断口 ----------

def thin_zhang_suen(mask, max_iter=40):
    """Zhang-Suen 细化：把任意粗细的笔画收成 1px 骨架，端点才好找。
    纯 numpy，不依赖 scipy/skimage；笔画太粗时迭代上限兜底。"""
    img = mask.astype(np.int16).copy()
    for _ in range(max_iter):
        changed = False
        for step in (0, 1):
            p = np.pad(img, 1)
            P2 = p[:-2, 1:-1]; P3 = p[:-2, 2:]; P4 = p[1:-1, 2:]; P5 = p[2:, 2:]
            P6 = p[2:, 1:-1]; P7 = p[2:, :-2]; P8 = p[1:-1, :-2]; P9 = p[:-2, :-2]
            B = P2 + P3 + P4 + P5 + P6 + P7 + P8 + P9
            seq = (P2, P3, P4, P5, P6, P7, P8, P9, P2)
            A = np.zeros_like(img)
            for i in range(8):
                A += ((seq[i] == 0) & (seq[i + 1] == 1)).astype(np.int16)
            base = (img == 1) & (B >= 2) & (B <= 6) & (A == 1)
            if step == 0:
                cond = base & ((P2 * P4 * P6) == 0) & ((P4 * P6 * P8) == 0)
            else:
                cond = base & ((P2 * P4 * P8) == 0) & ((P2 * P6 * P8) == 0)
            if cond.any():
                img[cond] = 0
                changed = True
        if not changed:
            break
    return img.astype(bool)


def check_breaks(path, outdir, max_break=14, dark_th=110, bg="auto"):
    rgba, (w, h) = load(path)
    rgb = rgba[..., :3]
    alpha = rgba[..., 3]
    if bg == "auto" and (alpha <= 16).mean() < 0.02:
        alpha = strip_bg(rgba, detect_bg_color(rgb, alpha))
    lum = rgb.astype(np.float32) @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    # 线稿不一定是黑的：只要是「跟底色明显不同」的像素都算墨（蓝色、红色线稿也能查）
    _bg = None
    if bg == "auto" and (rgba[..., 3] <= 16).mean() < 0.02:
        _bg = detect_bg_color(rgb, rgba[..., 3])
    elif isinstance(bg, tuple):
        _bg = bg
    if (alpha <= 16).mean() >= 0.02:
        # 带透明背景：先垫到白底上，再按「离底色远」算墨（否则填色块会被当成墨）
        _flat = rgb.astype(np.float32) * (alpha[..., None] / 255.0) + 255.0 * (1 - alpha[..., None] / 255.0)
        _flat = _flat.astype(np.uint8)
        _far = (np.abs(_flat.astype(np.int16) - 255).max(axis=2) > 25)
        dark = _far
    elif _bg is not None:
        _far = (np.abs(rgb.astype(np.int16) - np.array(_bg, dtype=np.int16)).max(axis=2) > 25)
        dark = _far & (alpha > 96)
    else:
        dark = (lum < dark_th) & (alpha > 96)

    # 断口真正害人的地方是「填色漏到背景里」。所以先直接找漏：填色像素紧贴着背景色。
    _opaque = alpha > 96
    if _bg is not None:
        _bgmask = (np.abs(rgb.astype(np.int16) - np.array(_bg, dtype=np.int16)).max(axis=2) <= 20) | (~_opaque)
    else:
        _bgmask = ~_opaque
    _fill = _opaque & ~dark & ~(np.abs(rgb.astype(np.int16) - np.array(_bg, dtype=np.int16)).max(axis=2) <= 20) if _bg is not None else (_opaque & ~dark)
    leaks = []
    if _fill.any() and _bgmask.any():
        _touch = np.zeros_like(_bgmask)
        for _dy in (-1, 0, 1):
            for _dx in (-1, 0, 1):
                if _dy == 0 and _dx == 0:
                    continue
                _touch |= np.roll(np.roll(_bgmask, _dy, 0), _dx, 1)
        # 只有「成片的填色」碰到背景才算漏；笔画边缘那圈抗锯齿碎点不算
        for _n, _bbox, _c, _pts in label_regions(_fill):
            if _n < 400:
                continue
            _m = np.zeros_like(_fill)
            _m[_pts[:, 0], _pts[:, 1]] = True
            _hit = _m & _touch
            if not _hit.any():
                continue
            for _hn, _hb, _hc, _hp in label_regions(_hit):
                leaks.append({"area": int(_hn), "bbox": [int(v) for v in _hb], "center": [round(float(_hc[0]), 1), round(float(_hc[1]), 1)]})


    # 先细化成骨架：粗笔画的线头在原始像素里邻居数往往 ≥2，只有骨架才稳定出现「1 邻居」的端点
    skel = thin_zhang_suen(dark)
    cnt = np.zeros_like(skel, dtype=np.uint8)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy == 0 and dx == 0:
                continue
            cnt += np.roll(np.roll(skel, dy, 0), dx, 1)
    # 修掉 roll 的环绕
    cnt[0, :] = np.maximum(cnt[0, :] - skel[-1, :], 0)
    cnt[-1, :] = np.maximum(cnt[-1, :] - skel[0, :], 0)
    cnt[:, 0] = np.maximum(cnt[:, 0] - skel[:, -1], 0)
    cnt[:, -1] = np.maximum(cnt[:, -1] - skel[:, 0], 0)

    ends = np.argwhere(skel & (cnt == 1))

    # 真断口 = 两个线头属于不同的连通块；同一块里的两个线头（U 形笔画的回弯）不是断口
    _comp = np.full(dark.shape, -1, dtype=np.int32)
    for _idx, _reg in enumerate(label_regions(dark)):
        _p = _reg[3]
        _comp[_p[:, 0], _p[:, 1]] = _idx

    # 断口：两块不同的墨离得够近（<= max_break），说明本来该连着却没接上。
    # 不用「两个端点面对面」来配，弯笔画的端头经常不正对，但两块墨之间的最近距离是可靠的。
    pairs = []
    seen_pairs = set()
    for y1, x1 in ends:
        y1 = int(y1); x1 = int(x1)
        c1 = int(_comp[y1, x1])
        if c1 < 0:
            continue
        _y0, _y1 = max(0, y1 - max_break), min(h, y1 + max_break + 1)
        _x0, _x1 = max(0, x1 - max_break), min(w, x1 + max_break + 1)
        _sub = dark[_y0:_y1, _x0:_x1]
        _subc = _comp[_y0:_y1, _x0:_x1]
        _cand = _sub & (_subc >= 0) & (_subc != c1)
        if not _cand.any():
            continue
        _ys, _xs = np.nonzero(_cand)
        _ys = _ys + _y0
        _xs = _xs + _x0
        _d2 = (_ys - y1) ** 2 + (_xs - x1) ** 2
        _k = int(np.argmin(_d2))
        _dd = float(_d2[_k]) ** 0.5
        if _dd < 1 or _dd > max_break:
            continue
        _x2, _y2 = int(_xs[_k]), int(_ys[_k])

        c2 = int(_comp[_y2, _x2])
        _key = (min(c1, c2), max(c1, c2))
        if _key in seen_pairs:
            continue
        seen_pairs.add(_key)
        # 缺口附近有没有填过色：有色的缺口更可能是「真断口」（漏出去过或正要漏）
        _ry0, _ry1 = max(0, min(y1, _y2) - 8), min(h, max(y1, _y2) + 9)
        _rx0, _rx1 = max(0, min(x1, _x2) - 8), min(w, max(x1, _x2) + 9)
        _near_fill = int(_fill[_ry0:_ry1, _rx0:_rx1].sum())
        pairs.append((x1, y1, _x2, _y2, _dd, _near_fill))

    pairs.sort(key=lambda p: -p[5])  # 有颜色的缺口排前面

    marks = [((x1 + x2) / 2, (y1 + y2) / 2, max(9, d / 2 + 5)) for (x1, y1, x2, y2, d, _nf) in pairs]

    out_img = os.path.join(outdir, os.path.splitext(os.path.basename(path))[0] + "-breaks.png")
    save_annotated(flatten_to_white(alpha, rgb), marks, out_img, color=(20, 120, 230), label=f"breaks: {len(marks)}")

    return {
        "file": path,
        "leaks": len(leaks),
        "leak_items": leaks[:40],
        "line_endpoints": int(len(ends)),
        "suspect_breaks": len(pairs),
        "items": [
            {"a": [int(x1), int(y1)], "b": [int(x2), int(y2)], "dist": round(float(d), 1)}
            for (x1, y1, x2, y2, d, _nf) in pairs
        ],
        "out": out_img,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["gap", "breaks", "all"])
    ap.add_argument("image")
    ap.add_argument("--min-area", type=int, default=30)
    ap.add_argument("--max-area", type=int, default=3000, help="大于这么多像素的洞不报（肉眼一眼能看见的）")
    ap.add_argument("--max-break", type=int, default=30, help="可疑断口的距离上限（宁可多圈，默认 30）")
    ap.add_argument("--out", default=None)
    ap.add_argument("--any-hole", action="store_true", help="线稿里只画线没填色的空腔也报（默认只报被填色包住的洞）")
    ap.add_argument("--bg", default="auto", help="auto 自动取四边中位色当背景；white 只认白底；none 不剥背景")
    args = ap.parse_args()

    # 默认写到临时目录，别把圈图丢进她的画稿文件夹
    outdir = args.out or os.path.join(tempfile.gettempdir(), "paint-check")
    os.makedirs(outdir, exist_ok=True)

    result = {}
    if args.cmd in ("gap", "all"):
        result["gap"] = check_gap(args.image, outdir, min_area=args.min_area, max_area=args.max_area, bg=args.bg, only_filled=not args.any_hole)
    if args.cmd in ("breaks", "all"):
        result["breaks"] = check_breaks(args.image, outdir, max_break=args.max_break, bg=args.bg)

    rep = os.path.join(outdir, os.path.splitext(os.path.basename(args.image))[0] + "-report.json")
    with open(rep, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

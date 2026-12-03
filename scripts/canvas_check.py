# -*- coding: utf-8 -*-
"""
画布速检：直接截取绘画软件窗口，不用导出，跑一遍漏色与断口。

用法：
  python canvas_check.py                    # 默认找 hsjpro 窗口
  python canvas_check.py --app photoshop
  python canvas_check.py --min-area 20 --max-break 25 --out <临时目录>

产物：<out>/capture-时间.png，以及 -gap.png、-breaks.png 两张圈图
输出：一段 JSON（stdout）
"""

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import time

from PIL import Image, ImageGrab, ImageOps
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import painter_helper as ph  # noqa: E402

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def process_name(pid):
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(h)


def find_window(fragment):
    """找最靠前的、进程名包含 fragment 的可见窗口，返回 (hwnd, rect, title, proc)"""
    fragment = fragment.lower()
    found = []

    candidates = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc = process_name(pid.value)
        if fragment and fragment not in proc:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        candidates.append((hwnd, buf.value, proc))
        return True

    user32.EnumWindows(cb, 0)
    # EnumWindows 按 z 序返回，最靠前的在前；先记住前台窗口
    fg = user32.GetForegroundWindow()

    SW_RESTORE = 9
    for hwnd, title, proc in candidates:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(0.25)
        rect = wt.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w < 600 or h < 400:
            continue
        found.append((hwnd, (rect.left, rect.top, rect.right, rect.bottom), title, proc, hwnd == fg, len(found)))

    if not found:
        names = ", ".join(sorted({c[2] for c in candidates})) or "（没有可见窗口）"
        return {"candidates": names}
    # 优先前台窗口，其次按 z 序（越靠前越可能是你正在看的那个）
    found.sort(key=lambda it: (0 if it[4] else 1, it[5]))
    best = found[0]
    return best[:4]



def longest_run(flags):
    """返回最长连续 True 段的 (start, end)"""
    best = (0, 0)
    start = None
    for i, v in enumerate(flags):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if i - start > best[1] - best[0]:
                best = (start, i)
            start = None
    if start is not None and len(flags) - start > best[1] - best[0]:
        best = (start, len(flags))
    return best


def guess_bg_color(img):
    """在画面上按网格采样，取出现最多的颜色当画布底色（灰底/白底都行）"""
    arr = np.array(img.convert("RGB"))
    h, w = arr.shape[:2]
    pts = []
    for fy in (0.15, 0.3, 0.5, 0.7, 0.85):
        for fx in (0.15, 0.3, 0.5, 0.7, 0.85):
            y, x = int(h * fy), int(w * fx)
            pts.append(tuple(int(v) // 8 for v in arr[y, x]))
    from collections import Counter
    cnt = Counter(pts)
    (q, n) = cnt.most_common(1)[0]
    if n < 4:
        return None
    return tuple(int(v) * 8 + 4 for v in q)


def detect_canvas_color(img, bg, tol=10, ratio_th=0.18):
    """按底色找画布：取「连成一片」的最大底色块的外框，而不是所有同色像素的包围盒"""
    arr = np.array(img.convert("RGB")).astype(np.int16)
    b = np.array(bg, dtype=np.int16)
    mask = np.abs(arr - b).max(axis=2) <= tol
    h, w = mask.shape
    if mask.mean() < 0.05:
        return None

    # 缩 4 倍再找连通块，省时间
    small = mask[::4, ::4]
    sh, sw = small.shape
    seen = np.zeros_like(small, dtype=bool)
    best = None
    import collections
    for y0 in range(sh):
        for x0 in range(sw):
            if not small[y0, x0] or seen[y0, x0]:
                continue
            q = collections.deque([(y0, x0)])
            seen[y0, x0] = True
            minx = maxx = x0
            miny = maxy = y0
            cnt = 0
            while q:
                y, x = q.popleft()
                cnt += 1
                if x < minx: minx = x
                if x > maxx: maxx = x
                if y < miny: miny = y
                if y > maxy: maxy = y
                for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < sh and 0 <= nx < sw and small[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        q.append((ny, nx))
            # 只看外框够大、并且填充率也够高（真的是一片，不是一圈边框）
            bw = (maxx - minx + 1) * 4
            bh = (maxy - miny + 1) * 4
            fill = cnt / max(1, (maxx - minx + 1) * (maxy - miny + 1))
            if bw < w * 0.08 or bh < h * 0.20 or fill < 0.35:
                continue
            if best is None or cnt > best[0]:
                best = (cnt, (minx * 4, miny * 4, (maxx + 1) * 4, (maxy + 1) * 4))

    if best is None:
        return None
    return list(best[1])


def to_rgba_bg_transparent(img, bg, tol=12):
    """把接近底色的像素当透明（白底、灰底、彩底都适用）"""
    arr = np.array(img.convert("RGB")).astype(np.int16)
    b = np.array(bg, dtype=np.int16)
    near = np.abs(arr - b).max(axis=2) <= tol
    alpha = np.where(near, 0, 255).astype(np.uint8)
    return Image.fromarray(np.dstack([np.array(img.convert("RGB")), alpha]), "RGBA")


def detect_canvas(img, white_th=190, ratio_th=0.25, bg=None, tol=10):
    """先按列找浅色区域，再在它的横向范围内按行找，得到画布矩形"""
    if bg is not None:
        return detect_canvas_color(img, bg, tol=tol)
    arr = np.array(img.convert("L"))
    h, w = arr.shape
    white = arr >= white_th

    col = white.mean(axis=0) > ratio_th
    x1, x2 = longest_run(col)
    if x2 - x1 < w * 0.08:
        return None

    row_frac = white[:, x1:x2].mean(axis=1)
    row = row_frac > ratio_th
    y1, y2 = longest_run(row)
    if y2 - y1 < h * 0.20:
        return None

    pad = 4
    return (max(0, x1 - pad), max(0, y1 - pad), min(w, x2 + pad), min(h, y2 + pad))


def to_rgba_white_transparent(img, white_th=246):
    """把接近纯白的像素当透明，这样「被线稿包住的白块」会被当成漏色洞"""
    arr = np.array(img.convert("RGB"))
    near_white = (
        (arr[..., 0] >= white_th) & (arr[..., 1] >= white_th) & (arr[..., 2] >= white_th)
    )
    alpha = np.where(near_white, 0, 255).astype(np.uint8)
    return Image.fromarray(np.dstack([arr, alpha]), "RGBA")


APP_NOT_CANVAS = {
    "hsjpro": ("首页", "主页", "草稿", "素材", "课堂"),
    "photoshop": ("开始", "Start", "主页", "Home", "Adobe Photoshop 202", "欢迎"),
    "sai2": ("无标题",),          # SAI2 的画布标题形如「xxx.sai2 - paint tool sai 2」，无标题即空白画布
    "clipstudiopaint": ("启动", "Start", "Clip Studio 首页"),
}


def not_canvas_words(proc, title):
    """按进程名挑标题关键词；认不出软件时用画世界Pro那一套做兜底"""
    proc = (proc or "").lower()
    for key, words in APP_NOT_CANVAS.items():
        if key in proc:
            return words
    return ("首页", "主页", "草稿", "素材", "课堂")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", default="hsjpro", help="进程名片段，默认 hsjpro")
    ap.add_argument("--min-area", type=int, default=30)
    ap.add_argument("--max-break", type=int, default=25)
    ap.add_argument("--bg", default="", help="手动指定画布底色，如 164 或 164,164,164")
    ap.add_argument("--out", default=os.path.join(os.environ.get("TEMP", "."), "paint-live"))
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    win = find_window(args.app)
    if isinstance(win, dict):
        print(json.dumps({"ok": False, "error": f"没找到进程名包含 {args.app} 的窗口", "seen": win.get("candidates")}, ensure_ascii=False))
        return
    if win is None:
        print(json.dumps({"ok": False, "error": "枚举窗口失败"}, ensure_ascii=False))
        return

    hwnd, (l, t, r, b), title, proc = win
    # 首页/草稿列表不是画布：直接说清楚，别在 UI 上乱报
    if any(k in title for k in not_canvas_words(proc, title)):
        print(json.dumps({
            "ok": False,
            "error": "当前窗口停在首页/草稿列表，不是画布。打开一张画、让画布在前台再扫一次",
            "window": {"title": title, "process": proc},
        }, ensure_ascii=False))
        return
    try:
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.35)
    except Exception:
        pass

    shot = ImageGrab.grab(bbox=(l, t, r, b))
    # 先按亮色找画布（白底/浅灰底都算）；找不到再采样画面主色（深灰/彩底）找一次
    bg = None
    canvas_box = None
    if bg is None:
        # 底色候选：绘图区里出现最多的几种颜色，挑「最像一块画板」的那个
        # （画板 = 一整块矩形、占画面一部分、被界面围住；界面/画布外区域通常是整屏或环形）
        _arr = np.asarray(shot.convert("RGB"))
        _H, _W = _arr.shape[:2]
        _view = _arr[int(_H * 0.08):int(_H * 0.95), int(_W * 0.14):int(_W * 0.90)]
        _q = (_view.reshape(-1, 3) // 4 * 4)
        _uniq, _counts = np.unique(_q, axis=0, return_counts=True)
        _order = np.argsort(-_counts)[:4]
        _best = None
        for _i in _order:
            if _counts[_i] / max(1, len(_q)) < 0.06:
                continue
            _cand = tuple(int(v) for v in _uniq[_i])
            _box = detect_canvas_color(shot, _cand, tol=10)
            if _box is None:
                continue
            _bw = _box[2] - _box[0]
            _bh = _box[3] - _box[1]
            _frac = (_bw * _bh) / float(_W * _H)
            if not (0.05 <= _frac <= 0.90):
                continue
            # 画板在中间；贴着窗口左右边缘的整块是工具栏/图层面板，排掉
            _cx = (_box[0] + _box[2]) / 2.0 / _W
            _cy = (_box[1] + _box[3]) / 2.0 / _H
            if not (0.22 <= _cx <= 0.88 and 0.12 <= _cy <= 0.92):
                continue
            if _bw < 0.12 * _W or _bh < 0.18 * _H:
                continue
            # 画板框内的该颜色占比，越接近一整块越好
            _patch = _arr[_box[1]:_box[3], _box[0]:_box[2]].astype(np.int16)
            _same = (np.abs(_patch - np.array(_cand, dtype=np.int16)).max(axis=2) <= 10).mean()
            _score = _same * (1.0 - abs(_frac - 0.35))
            if _best is None or _score > _best[0]:
                _best = (_score, _cand, _box)
        if _best is not None:
            bg = _best[1]
            canvas_box = _best[2]
    for th in (190, 150, 120):
        if canvas_box is not None:
            break
        canvas_box = detect_canvas(shot, white_th=th)
    if canvas_box is None:
        bg = guess_bg_color(shot)
        if bg is not None:
            canvas_box = detect_canvas(shot, bg=bg)
    if canvas_box is None:
        print(json.dumps({
            "ok": False,
            "error": "当前画面里找不到画布区域（白底灰底都试过了），先把画布切到前台再试",
            "window": {"title": title, "process": proc},
        }, ensure_ascii=False))
        return
    if args.bg.strip():
        _parts = [int(x) for x in args.bg.replace(" ", "").split(",") if x.strip()]
        if len(_parts) == 1:
            bg = (_parts[0],) * 3
        elif len(_parts) >= 3:
            bg = tuple(_parts[:3])
    if bg is None:
        # 主题白/黑都不影响：底色先取画布四角（画布底色总在角上），四角不一致再退回九宫格
        probe = shot.crop(canvas_box)
        _arr = np.asarray(probe.convert("RGB"))
        _h, _w = _arr.shape[:2]
        _k = max(8, min(24, min(_h, _w) // 8))
        _patches = [
            _arr[:_k, :_k], _arr[:_k, -_k:], _arr[-_k:, :_k], _arr[-_k:, -_k:],
        ]
        _meds = [np.median(pt.reshape(-1, 3), axis=0) for pt in _patches]
        _spread = max(float(np.abs(m - _meds[0]).max()) for m in _meds)
        if _spread <= 26:
            bg = tuple(int(v) for v in np.median(np.array(_meds), axis=0))
        else:
            bg = guess_bg_color(probe)
    x1, y1, x2, y2 = canvas_box
    inset = 12
    shot = shot.crop((x1 + inset, y1 + inset, x2 - inset, y2 - inset))
    # 加一圈底色边（白底用白，灰底用灰），保证边缘可作为「外部」起点
    shot = ImageOps.expand(shot, border=10, fill=tuple(bg) if bg else (255, 255, 255))
    stamp = time.strftime("%H%M%S")
    base = os.path.join(args.out, f"capture-{stamp}")
    raw_path = base + ".png"
    shot.save(raw_path)

    rgba = to_rgba_bg_transparent(shot, bg) if bg else to_rgba_white_transparent(shot)
    prep_path = base + "-prep.png"
    rgba.save(prep_path)

    gap = ph.check_gap(prep_path, args.out, min_area=args.min_area)
    brk = ph.check_breaks(prep_path, args.out, max_break=args.max_break)

    for p in (prep_path,):
        try:
            os.remove(p)
        except OSError:
            pass

    print(
        json.dumps(
            {
                "ok": True,
                "window": {"title": title, "process": proc, "rect": [l, t, r, b]},
                "canvas_box": canvas_box,
                "bg_color": bg,
                "capture": raw_path,
                "gap": gap,
                "breaks": brk,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

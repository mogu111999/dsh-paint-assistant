# -*- coding: utf-8 -*-
"""
rest_reminder.py · 画画久了挡你一下

检测画画软件是不是在前台，连着用太久就跳一个置顶小窗挡在最上面，
点窗口里那块「我起来了」才放你走（默认强制，可用 --soft 关掉）。

用法：
  python rest_reminder.py                          # 默认：连续 120 分钟提醒，强制，黑色默认窗
  python rest_reminder.py --minutes 30
  python rest_reminder.py --soft                   # 角落小窗，5 秒自动消失
  python rest_reminder.py --apps hsjpro,Photoshop  # 只盯这些进程

  用自己的画当窗口（点图里那块框就关）：
  python rest_reminder.py --image D:\\画\\tanchuang.png --layout tanchuang

依赖：标准库 + tkinter，不用装东西。
"""

import argparse
import atexit
import ctypes
import ctypes.wintypes as wt
import os
import sys
import tempfile
import time
import tkinter as tk
from tkinter import font as tkfont

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
DEFAULT_APPS = ["hsjpro", "photoshop", "clipstudiopaint", "sai2", "procreate", "krita"]

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.path.dirname(HERE)
DEFAULT_IMAGE = "popup-tanchuang.png"

# 单实例标记：已经有一个在盯着，就不要再起第二个（否则会弹两次窗）
PIDFILE = os.path.join(tempfile.gettempdir(), "paint-reminder.pid")

FR_PRIVATE = 0x10


def _process_image_name(pid):
    """活着就返回进程可执行文件名（小写），死了返回 None"""
    if not pid or pid <= 0:
        return None
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value.split("\\")[-1].lower()
        return ""
    finally:
        kernel32.CloseHandle(h)


def read_pidfile():
    try:
        with open(PIDFILE, "r", encoding="utf-8") as f:
            return int((f.read() or "0").strip() or 0)
    except (OSError, ValueError):
        return 0


def clear_pidfile():
    try:
        os.remove(PIDFILE)
    except OSError:
        pass


def running_pid():
    """如果有个真在跑的提醒进程，返回它的 pid；否则 0"""
    pid = read_pidfile()
    if pid and pid != os.getpid():
        name = _process_image_name(pid)
        # 只认 python 系进程，免得 pid 被系统复用后误杀别人
        if name and "python" in name:
            return pid
    if pid:
        clear_pidfile()
    return 0


def stop_running(quiet=False):
    pid = running_pid()
    if not pid:
        if not quiet:
            print("没有在跑的久坐提醒")
        return 0
    h = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
    if not h:
        print(f"找到了 pid {pid}，但没权限结束它", file=sys.stderr)
        return 1
    try:
        kernel32.TerminateProcess(h, 1)
    finally:
        kernel32.CloseHandle(h)
    clear_pidfile()
    print(f"已停掉久坐提醒（pid {pid}）")
    return 0


def claim_pidfile():
    """拿到单实例锁就返回 True 并写下 pid，否则 False"""
    pid = running_pid()
    if pid:
        return False
    try:
        with open(PIDFILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    atexit.register(clear_pidfile)
    return True


def foreground_process_name():
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value.split("\\")[-1].lower()
        return ""
    finally:
        kernel32.CloseHandle(h)


def resolve_file(path, extra_dirs=()):
    """相对路径依次按：当前目录 / 脚本目录 / 插件根目录 / assets / 额外目录 找。"""
    if not path:
        return None
    cands = [path]
    if not os.path.isabs(path):
        for base in (HERE, PLUGIN_ROOT, os.path.join(PLUGIN_ROOT, "assets"), *extra_dirs):
            cands.append(os.path.join(base, path))
            cands.append(os.path.join(base, os.path.basename(path)))
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def load_private_font(path):
    """把 .ttf/.otf 临时注册进本进程（不装进系统），返回字体文件里的族名（取不到就返回 None）。"""
    if not path or not os.path.isfile(path):
        return None
    if not gdi32.AddFontResourceExW(path, FR_PRIVATE, 0):
        return None
    try:
        # 读字体表里的 name 表拿族名，省得用户还得手动填
        import struct
        data = open(path, "rb").read()
        num_tables = struct.unpack(">H", data[4:6])[0]
        name_off = name_len = None
        for i in range(num_tables):
            off = 12 + i * 16
            tag = data[off:off + 4]
            if tag == b"name":
                name_off, name_len = struct.unpack(">II", data[off + 8:off + 16])
                break
        if name_off is None:
            return None
        fmt, count, str_off = struct.unpack(">HHH", data[name_off:name_off + 6])
        best = None
        for i in range(count):
            rec = name_off + 6 + i * 12
            pid, eid, lid, nid, ln, ou = struct.unpack(">HHHHHH", data[rec:rec + 12])
            if nid != 1:      # 1 = 字体族名
                continue
            raw = data[name_off + str_off + ou: name_off + str_off + ou + ln]
            try:
                text = raw.decode("utf-16-be") if pid == 3 else raw.decode("latin-1")
            except Exception:
                continue
            if pid == 3 and lid == 0x409:
                return text
            if best is None:
                best = text
        return best
    except Exception:
        return None


def _placement(root, w, h, soft):
    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    if soft:
        return f"{w}x{h}+{sw - w - 24}+{sh - h - 80}"
    return f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}"


def show_image_window(image_path, scale, minutes, on_done, soft=False,
                      title_text=None, note_text=None, tap_text="我起来了",
                      layout="tanchuang", bg="#000000", font_file=None,
                      font_family=None, dark_text="#1a1a1a", light_text="#f2f4ff",
                      transparent=False):
    """整窗就是一张画；蓝条写时长、空白处写提醒、她画的那块框就是「我起来了」的按钮。"""
    root = tk.Tk()
    root.overrideredirect(True)          # 没有标题栏，整窗就是那张画
    root.attributes("-topmost", True)
    if transparent:
        bg = "#010203"                   # 透明区统一填这个色，再把它设成窗口透明色
        root.configure(bg=bg)
        try:
            root.wm_attributes("-transparentcolor", bg)
        except tk.TclError:
            pass
    else:
        root.configure(bg=bg)

    img = tk.PhotoImage(file=image_path)
    if scale and scale > 1:
        img = img.subsample(int(scale))
    W, H = img.width(), img.height()
    root.geometry(_placement(root, W, H, soft))

    canvas = tk.Canvas(root, width=W, height=H, highlightthickness=0, bd=0, bg=bg)
    canvas.pack(fill="both", expand=True)
    canvas.create_image(0, 0, anchor="nw", image=img)
    canvas.imgref = img

    fam = font_family
    if not fam and font_file:
        fam = load_private_font(resolve_file(font_file))
    fam = fam or "Microsoft YaHei"

    def font(size, bold=True):
        return tkfont.Font(family=fam, size=size, weight="bold" if bold else "normal")

    # 所有坐标按她画布 840x400 的比例算，换大换小都跟着走
    sx, sy = W / 840.0, H / 400.0
    box = (int(232 * sx), int(316 * sy), int(604 * sx), int(364 * sy))
    box_x0, box_y0, box_x1, box_y1 = box

    if title_text:
        canvas.create_text(int(40 * sx), int(70 * sy), anchor="w",
                           text=title_text.replace("{minutes}", str(minutes)),
                           font=font(max(12, int(19 * sy))), fill=light_text)
    if note_text:
        canvas.create_text(int(60 * sx), int(232 * sy), anchor="w",
                           text=note_text, font=font(max(10, int(15 * sy)), bold=False),
                           fill=dark_text)

    def done():
        try:
            root.destroy()
        except Exception:
            pass
        on_done()

    # 框里那块字，整片框都能点
    tap = canvas.create_text((box_x0 + box_x1) // 2, (box_y0 + box_y1) // 2,
                             text=tap_text, font=font(max(11, int(14 * sy))), fill=dark_text)

    def in_box(x, y):
        return box_x0 <= x <= box_x1 and box_y0 <= y <= box_y1

    def on_click(event):
        if in_box(event.x, event.y):
            done()

    def on_move(event):
        inside = in_box(event.x, event.y)
        canvas.configure(cursor="hand2" if inside else "")

    canvas.bind("<Button-1>", on_click)
    canvas.bind("<Motion>", on_move)

    if soft:
        root.after(5000, done)
    else:
        root.protocol("WM_DELETE_WINDOW", lambda: None)

        def keep_on_top():
            try:
                root.lift()
                root.attributes("-topmost", True)
            except Exception:
                return
            root.after(800, keep_on_top)

        root.after(800, keep_on_top)
    root.mainloop()


def show_break_window(minutes, on_done, soft=False):
    root = tk.Tk()
    root.title("该起来动一动了")
    root.attributes("-topmost", True)
    root.configure(bg="#1b1b1b")

    w, h = 420, 200
    root.geometry(_placement(root, w, h, soft))

    f1 = tkfont.Font(family="Microsoft YaHei", size=15, weight="bold")
    f2 = tkfont.Font(family="Microsoft YaHei", size=10)

    tk.Label(root, text=f"你已经连着画了 {minutes} 分钟", font=f1, fg="#f2f2f2", bg="#1b1b1b").pack(pady=(26, 6))
    tk.Label(root, text="起来走走，喝口水，眼睛看看远处", font=f2, fg="#bdbdbd", bg="#1b1b1b").pack()

    def done():
        try:
            root.destroy()
        except Exception:
            pass
        on_done()

    btn = tk.Button(root, text="我起来了", command=done, font=f2, bg="#2f6f4f", fg="white",
                    activebackground="#3a8a62", activeforeground="white", relief="flat", padx=18, pady=6)
    btn.pack(pady=20)

    if soft:
        root.after(5000, done)
    else:
        root.protocol("WM_DELETE_WINDOW", lambda: None)  # 不让直接关
    root.mainloop()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=int, default=120)
    ap.add_argument("--apps", default=",".join(DEFAULT_APPS))
    ap.add_argument("--soft", action="store_true")
    ap.add_argument("--idle-reset", type=int, default=5, help="离开画画软件超过这么多分钟就重新计时")
    ap.add_argument("--accumulate", action="store_true", help="累计模式：切走只暂停，不清零")
    ap.add_argument("--tier", action="append", default=[], metavar="MIN:TEXT",
                    help="按累计分钟数换文案，格式 分钟:标题|提醒|按钮，可重复，取不超过当前分钟数里最大的那条")
    ap.add_argument("--first-text", default=None, metavar="TEXT",
                    help="只给第一次弹窗用的文案，格式 标题|提醒|按钮")
    ap.add_argument("--once", action="store_true", help="只提醒一次就退出")
    ap.add_argument("--now", action="store_true", help="立刻弹一次试看窗，点掉就退出（不用等时长）")
    ap.add_argument("--image", default=None,
                    help="用自己画的图当窗口（PNG/GIF），不给就用 assets 里自带那张")
    ap.add_argument("--image-scale", type=int, default=1, help="图按几倍缩小显示，默认 1（原尺寸）")
    ap.add_argument("--title-text", default="你已经画了 {minutes} 分钟", help="图上蓝条里的字，{minutes} 会被替换")
    ap.add_argument("--note-text", default="无名提醒：你该动一动了", help="图里空白处那行字")
    ap.add_argument("--tap-text", default="我起来了", help="框里那行字；整块框都能点")
    ap.add_argument("--font-file", default=os.path.join("fonts", "ZCOOLKuaiLe-Regular.ttf"),
                    help="字体文件（.ttf/.otf），只在本进程里临时加载")
    ap.add_argument("--font-family", help="直接用系统里已装的字体族名")
    ap.add_argument("--bg", default="#000000", help="图的透明处填什么颜色")
    ap.add_argument("--transparent", action="store_true",
                    help="透明区做成真透明（Windows 专用，配合透明背景的 PNG）")
    ap.add_argument("--stop", action="store_true", help="停掉正在跑的提醒，然后退出")
    ap.add_argument("--status", action="store_true", help="看看现在有没有在跑，然后退出")
    args = ap.parse_args()

    if args.stop:
        return stop_running()
    if args.status:
        pid = running_pid()
        print(f"在跑，pid {pid}" if pid else "没在跑")
        return 0

    # 单实例：已经有一个在盯着就不要起第二个（--now 只是试看一次，不占位）
    if not args.now and not claim_pidfile():
        print(f"已经有一个在跑了（pid {read_pidfile()}），这次不再开新的；要换参数先用 --stop 停掉")
        return 0

    image_path = resolve_file(args.image or DEFAULT_IMAGE)
    if args.image and not image_path:
        print(f"找不到图：{args.image}", file=sys.stderr)
        return 2
    if not image_path:
        print(f"没找到自带弹窗图 {DEFAULT_IMAGE}，退回默认黑窗", file=sys.stderr)

    apps = [a.strip().lower() for a in args.apps.split(",") if a.strip()]
    limit = args.minutes * 60
    idle_limit = args.idle_reset * 60

    started = None
    away_since = None

    print(f"盯着这些程序：{', '.join(apps)}；连续 {args.minutes} 分钟提醒一次")
    if image_path:
        print(f"弹窗用图：{image_path}")

    def pop(tier_minutes=None, first=False):
        cur = args.minutes if tier_minutes is None else int(tier_minutes)
        # [local patch 2026-12-06] 支持按累计分钟数切换文案：--tier 分钟:标题|提醒|按钮
        title, note, tap = args.title_text, args.note_text, args.tap_text
        if first and args.first_text:
            seg = args.first_text.split("|")
            if len(seg) >= 1 and seg[0]:
                title = seg[0]
            if len(seg) >= 2 and seg[1]:
                note = seg[1]
            if len(seg) >= 3 and seg[2]:
                tap = seg[2]
        if args.tier:
            best = None
            for spec in args.tier:
                parts = spec.split(":", 1)
                if len(parts) != 2:
                    continue
                try:
                    m = int(parts[0])
                except ValueError:
                    continue
                if cur >= m and (best is None or m > best[0]):
                    best = (m, parts[1])
            if best:
                seg = best[1].split("|")
                if len(seg) >= 1 and seg[0]:
                    title = seg[0]
                if len(seg) >= 2 and seg[1]:
                    note = seg[1]
                if len(seg) >= 3 and seg[2]:
                    tap = seg[2]
        if image_path:
            show_image_window(image_path, args.image_scale, cur, lambda: None,
                              soft=args.soft, title_text=title,
                              note_text=note, tap_text=tap,
                              bg=args.bg, font_file=args.font_file, transparent=args.transparent,
                              font_family=args.font_family)
        else:
            show_break_window(args.minutes, lambda: None, soft=args.soft)

    if args.now:
        pop()
        return 0

    # [local patch 2026-12-05] 改成按「实际在画画的时间」累计，切走只是暂停
    painted = 0.0
    session_painted = 0.0
    pop_count = 0
    last_tick = time.time()
    while True:
        name = foreground_process_name()
        is_painting = any(a in name for a in apps)
        now = time.time()
        delta = now - last_tick
        last_tick = now

        if is_painting:
            away_since = None
            painted += delta
            session_painted += delta
            if painted >= limit:
                pop(session_painted // 60, first=(pop_count == 0))
                pop_count += 1
                painted = 0.0
                painted_at = now
                if args.once:
                    return
        else:
            if away_since is None:
                away_since = now
            elif args.accumulate:
                # 累计模式：离开超过 idle_limit 才清零，否则只暂停
                if now - away_since >= idle_limit:
                    painted = 0.0
            else:
                # 旧行为：一离开就清零
                painted = 0.0

        time.sleep(5)


if __name__ == "__main__":
    main()



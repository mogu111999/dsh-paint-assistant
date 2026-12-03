# -*- coding: utf-8 -*-
"""临时测试：把 rest_reminder 的图窗开 0.6 秒、截图、关掉。"""
import os, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tkinter as tk
import rest_reminder as rr

# 1) 造一张 840x400 的测试图（有渐变和一块深色，方便看字压上去的效果）
from PIL import Image, ImageDraw
img = Image.new("RGB", (840, 400), (246, 240, 228))
d = ImageDraw.Draw(img)
for i in range(400):
    d.line([(0, i), (840, i)], fill=(246 - i // 6, 238 - i // 8, 226 - i // 10))
d.ellipse([520, 40, 800, 320], fill=(214, 180, 140))
d.rectangle([0, 300, 840, 400], fill=(235, 225, 210))
p = os.path.join(os.environ["TEMP"], "rest-test.png")
img.save(p)
print("test image:", p, img.size)

# 2) 改成开 0.6 秒后自动关，并截图
orig_mainloop = tk.Tk.mainloop

def fake_mainloop(self, n=0):
    self.withdraw()          # 测的时候不上屏，别挡她画画
    self.update()
    print("geometry:", self.geometry(), "size:", self.winfo_reqwidth(), "x", self.winfo_reqheight())
    self.after(50, self.destroy)
    orig_mainloop(self, n)

tk.Tk.mainloop = fake_mainloop
rr.show_image_window(p, 2, 120, lambda: None, soft=False,
                     text="你已经连着画了 {minutes} 分钟", button_text="我起来了")
print("window closed ok")

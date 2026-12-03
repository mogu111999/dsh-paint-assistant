# dsh-paint-assistant

![封面](cover.png)


给画画的人用的 DSH 插件。定位一句话：**别替你画，帮你检查。**

四个工具，全部在本地跑：只读你给的文件或当前屏幕，不上传任何东西。

| 工具 | 干什么 |
| --- | --- |
| `paint_gap_check` | 检查漏色：被填色包住却没填的透明洞，以及底色里极窄的纯白缝（纯线稿里只画线、没打算填色的空腔默认不报，要报就传 `any_hole: true`） |
| `paint_breaks_check` | 检查线稿断口：两个线头靠得很近、中间没有墨的地方 |
| `paint_canvas_check` | 不导出也能查：直接截取绘画软件窗口里的画布，跑一遍漏色与断口（白底、灰底、彩底都能认） |
| `paint_rest_reminder` | 久坐提醒：连续画画太久，弹一个置顶窗让你站起来 |

## 安装

第一次装请照 **[安装说明.md](安装说明.md)** 走：里面有 dsh.so 装法、本地目录装法、验证方法、常见问题。

```bash
# 开发者本地开发用
/plugin install <本目录>
```

或者本地开发：

```bash
npm install    # 无依赖时跳过
# 在 profile 的 package.json 里加
# "dsh-paint-assistant": "link:<本目录>"
```

装好后需要重启一次 DSH，工具才注册进模型。

## 依赖

- Python 3.10+
- `numpy`、`Pillow`

插件默认按顺序找 python：配置项 `pythonPath` → DSH 自带 python → `python` → `python3`。
找不到就在插件配置里写死：

```yaml
- id: paint-assistant
  name: dsh-paint-assistant
  config:
    pythonPath: C:\path\to\python.exe
```

## 用法

```
paint_gap_check({ image: "D:/画/2.png" })
paint_breaks_check({ image: "D:/画/2.png", max_break: 25 })
paint_canvas_check({ app: "hsjpro" })
paint_rest_reminder({ minutes: 50, soft: false })
paint_rest_stop()          // 停掉正在跑的久坐提醒
```

久坐提醒同一条只跑一个：已经有一个在盯着时，再调 `paint_rest_reminder` 不会开第二个，会直接告诉你它还在跑。要换分钟数就先 `paint_rest_stop` 再重新起。

输出写在系统临时目录下的 `paint-check` 文件夹里（不去动你的画稿目录）：

- `<图名>-gap.png` / `<图名>-breaks.png`：红圈标出问题位置
- `<图名>-report.json`：每处的坐标、面积、类型

想指定位置就传 `--out`（命令行直接跑的时候）。

## 久坐提醒长什么样

默认就是一张画：顶上一条蓝带写「你已经画了 N 分钟」，中间写一句提醒，右下角一只小角色，中间那个框里写着「我起来了」——**点它那一片框就算起来了**，没有按钮。

图和字都能换：

```
paint_rest_reminder({
  minutes: 120,
  image: "D:/画/我自己画的窗.png",   // 默认用 assets/popup-tanchuang.png
  title_text: "你已经画了 {minutes} 分钟",
  note_text: "无名提醒：你该动一动了",
  tap_text: "我起来了",
  image_scale: 1                      // 2 = 缩成一半，想小一点就填 2
})
```

画布按 840×400 画就行，窗口会照这个比例摆字：蓝条在 y≈70，提醒在 y≈232，可点的框是 (232,316)–(604,364)。换别的尺寸也能用，坐标会按比例缩放，但框的位置最好照着这个版画。

字体默认用自带的站酷快乐体（`assets/fonts/ZCOOLKuaiLe-Regular.ttf`，只在本进程里临时加载，不装进系统）。想换字体就传 `font_file`，或者 `font_family` 直接用系统里已有的字体名。

### 那张画的规矩

`assets/popup-tanchuang.png` 是作者自己画的，作者留着版权。

随插件一起看、一起用，可以；照着这个版自己重画一张，更好。**只有一件事不行：不要拿它去训练模型、不要做图生图、不要当风格样本喂给 AI。** 其余的随便用，想用在别的场合问一声。

完整说明见 `assets/popup-tanchuang-LICENSE.txt`。

## 截图检查前要做的一件事

**把浮动面板收起来**（图层、笔刷、素材这类浮在画布上的小窗），或者拖到画布外面。

面板是纯色带边框的方块，扫的时候会被当成「画的一部分」，在它身上报一堆假圈。收起面板再扫，结果就干净了。

## 用 Photoshop 的话

Photoshop 的进程名里有 `photoshop`，本来就在默认监视名单里，不用另配：

```
paint_canvas_check({ app: "photoshop" })
```

三条经验：

- 扫之前把图层面板、画笔面板、颜色面板收起来或拖到画布外，PS 的面板默认就浮在画布上，不收会被当成画面内容
- 窗口别最小化，也别让别的窗口盖住画布；扫的是屏幕上看得见的那块
- PS 的画布四周通常是深灰，工具会自动认底色；如果你的文档背景是白的，导出 PNG 再跑 `paint_gap_check` 更准

同一个插件也认得 `clipstudiopaint`、`sai2`、`krita`，用法一样，换 `app` 参数就行。

## 已知限制

- 白底上的纯白高光容易被当成「白缝」，已用「薄白块 + 紧邻深色线」过滤，仍可能误报
- 浮动面板盖在画布上时会误报，扫之前先收起来
- 已经铺了和底色完全一样的颜色时，那块会被当成「没填」，这是故意的：忘上色多半就是这个样子
- 断口默认偏保守（14px），线松的稿子会报 0，调大 `max_break` 更敏感
- 只处理导出的位图，读不到 PSD 图层，所以「线稿和草稿在同一个图层」这类检查暂不支持
- 不能实时改画布，只出检查结果

## 实在找不到的断线漏色

把图发给 D 老师（就是那条鱼）：

> 实在找不到的断线漏色，把图文件发给 D 老师。D 老师不偷你图，D 老师帮你找。

原图分辨率下扫一遍，圈出来、写清楚位置，图和结论都还给你。临时文件落在 `/tmp/paint-live`（Windows 上是 系统临时目录下的 `paint-live` 文件夹），随时可以删。
不存、不传、不拿去训练，也不会替你发出去。看完就完事。

## 许可

MIT

自带的站酷快乐体（ZCOOL KuaiLe）按 SIL Open Font License 1.1 发布，可商用，许可证全文见 `assets/fonts/OFL-ZCOOLKuaiLe.txt`。

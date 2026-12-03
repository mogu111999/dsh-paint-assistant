import { spawn, spawnSync } from 'node:child_process'
import os from 'node:os'
import { existsSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

export const name = 'paint-assistant'
export const inject = ['tools']

const here = dirname(fileURLToPath(import.meta.url))
const scriptsDir = join(here, 'scripts')

let defineToolCache

/** 宿主可能把插件当成外链目录加载，此时 import('@deepseek-ai/dsh-tools') 解析不到，需要直接去 asar 里取 */
function toolsPathCandidates() {
  const list = []
  if (process.env.DSH_TOOLS_PATH) list.push(process.env.DSH_TOOLS_PATH)
  if (process.resourcesPath) {
    list.push(join(process.resourcesPath, 'app.asar', 'dsh', 'node_modules', '@deepseek-ai', 'dsh-tools', 'lib', 'index.js'))
    list.push(join(process.resourcesPath, 'app', 'dsh', 'node_modules', '@deepseek-ai', 'dsh-tools', 'lib', 'index.js'))
  }
  list.push(join(here, 'node_modules', '@deepseek-ai', 'dsh-tools', 'lib', 'index.js'))
  return list
}

async function getDefineTool() {
  if (defineToolCache) return defineToolCache
  try {
    const mod = await import('@deepseek-ai/dsh-tools')
    if (mod?.defineTool) {
      defineToolCache = mod.defineTool
      return defineToolCache
    }
  } catch {
    // 解析不到就走下面的回退
  }
  for (const candidate of toolsPathCandidates()) {
    if (!existsSync(candidate)) continue
    const mod = await import(pathToFileURL(candidate).href)
    if (mod?.defineTool) {
      defineToolCache = mod.defineTool
      return defineToolCache
    }
  }
  throw new Error('拿不到 defineTool：请设置 DSH_TOOLS_PATH 指向 @deepseek-ai/dsh-tools/lib/index.js')
}

let chosenPython

function probePython(cmd, pre = []) {
  try {
    const r = spawnSync(cmd, [...pre, '-c', 'import PIL'], {
      encoding: 'utf8',
      timeout: 20000,
      windowsHide: true,
      env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
    })
    return r.status === 0
  } catch {
    return false
  }
}

/** 候选解释器：配置 > DSH_PYTHON > DSH 自带的 python > py -3 > python3 > python */
function pythonCandidates(configured) {
  const list = []
  const push = (cmd, pre = []) => {
    if (cmd && !list.some((c) => c.cmd === cmd && c.pre.join(' ') === pre.join(' '))) list.push({ cmd, pre })
  }
  push(configured)
  push(process.env.DSH_PYTHON)
  const home = process.env.USERPROFILE || process.env.HOME || ''
  const bundled = ['dsh-runtimes', 'dsh-primary-runtime', 'dependencies', 'python', 'python.exe']
  if (home) push(join(home, '.dsh', ...bundled))
  if (process.env.DSH_HOME) push(join(process.env.DSH_HOME, ...bundled))
  push('py', ['-3'])
  push('python3')
  push('python')
  return list
}

function pickPython(configured) {
  for (const cand of pythonCandidates(configured)) {
    // 绝对路径不存在的直接跳过；只有名字的交给 PATH
    if ((cand.cmd.includes('\\') || cand.cmd.includes('/')) && !existsSync(cand.cmd)) continue
    if (probePython(cand.cmd, cand.pre)) return cand
  }
  return { cmd: 'python', pre: [] }
}

function getPython(configured) {
  if (!chosenPython) chosenPython = pickPython(configured)
  return chosenPython
}

function runPy(python, script, args, timeoutMs = 120000) {
  const r = spawnSync(python.cmd, [...python.pre, join(scriptsDir, script), ...args], {
    encoding: 'utf8',
    timeout: timeoutMs,
    windowsHide: true,
    maxBuffer: 8 * 1024 * 1024,
    env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
  })
  return { code: r.status ?? -1, stdout: r.stdout ?? '', stderr: r.stderr ?? '' }
}

function summarise(stdout) {
  try {
    const parsed = JSON.parse(stdout)
    const parts = []
    if (parsed.gap) {
      const g = parsed.gap
      parts.push(`漏色：透明洞 ${g.transparent_holes} 处，白缝 ${g.white_gaps} 处，浅缝 ${g.light_seams ?? 0} 处`)
      parts.push(`圈图：${g.out}`)
    }
    if (parsed.breaks) {
      const b = parsed.breaks
      parts.push(`线稿断口：端点 ${b.line_endpoints} 个，疑似断口 ${b.suspect_breaks} 处；填色漏出 ${b.leaks ?? 0} 处`)
      parts.push(`圈图：${b.out}`)
    }
    return parts.length ? parts.join('\n') : stdout.slice(0, 2000)
  } catch {
    return stdout.slice(0, 2000)
  }
}

const renderText = (_args, value) => [{ type: 'text', text: String(value) }]

export async function apply(ctx, config = {}) {
  const defineTool = await getDefineTool()
  const python = getPython(config.pythonPath)

  const gapTool = defineTool({
    name: 'paint_gap_check',
    description:
      '检查绘画导出图里的未填色缝隙：被填色包住的透明洞，以及色块内部的细白缝。默认只报被填色围住的洞，纯线稿里只画线没填色的空腔不算（要一起报就传 any_hole=true）。会在临时目录生成一张圈了红圈的副本，并返回数量和路径。',
    timeoutMs: 180000,
    parameters: {
      image: { type: 'string', required: true, description: '导出图的绝对路径，PNG 带 alpha 最好。' },
      min_area: { type: 'integer', description: '小于这么多像素的斑点忽略，默认 30。' },
      any_hole: { type: 'boolean', description: 'true = 连纯线稿里的空腔也报（默认 false，只报被填色包住的洞）。' },
    },
    output: { schema: { type: 'string' }, render: renderText },
    async execute(args) {
      if (!existsSync(args.image)) return `找不到文件：${args.image}`
      const argv = ['gap', args.image, '--min-area', String(args.min_area ?? 30)]
      if (args.any_hole === true) argv.push('--any-hole')
      const r = runPy(python, 'painter_helper.py', argv)
      if (r.code !== 0) return `检查失败（退出码 ${r.code}）：${r.stderr.slice(0, 800)}`
      return summarise(r.stdout)
    },
  })

  const breaksTool = defineTool({
    name: 'paint_breaks_check',
    description:
      '检查线稿断口：找出彼此靠近、中间没有墨线的两个线头，可能是画断了。会生成一张圈图副本并返回数量。',
    timeoutMs: 180000,
    parameters: {
      image: { type: 'string', required: true, description: '导出图的绝对路径。' },
      max_break: { type: 'integer', description: '两个线头相距多少像素以内算疑似断口，默认 30（宁可多圈）。' },
    },
    output: { schema: { type: 'string' }, render: renderText },
    async execute(args) {
      if (!existsSync(args.image)) return `找不到文件：${args.image}`
      const r = runPy(python, 'painter_helper.py', ['breaks', args.image, '--max-break', String(args.max_break ?? 30)])
      if (r.code !== 0) return `检查失败（退出码 ${r.code}）：${r.stderr.slice(0, 800)}`
      return summarise(r.stdout)
    },
  })

  const restTool = defineTool({
    name: 'paint_rest_reminder',
    description:
      '后台启动久坐提醒：监视前台进程，连续画画超过设定分钟数后弹出置顶窗口。立即返回，不阻塞。',
    timeoutMs: 30000,
    parameters: {
      minutes: { type: 'integer', description: '连续多少分钟后提醒，默认 120。' },
      soft: { type: 'boolean', description: 'true 用小角落窗口，5 秒后自动关闭；默认强制提醒。' },
      apps: { type: 'string', description: '要监视的进程名片段，逗号分隔，默认 hsjpro,photoshop,clipstudiopaint,sai2,procreate,krita。' },
      image: { type: 'string', description: '用自己的图当弹窗（PNG/GIF）。可给绝对路径，也可给插件 assets 里的文件名。不给就用自带的 assets/popup-tanchuang.png。' },
      title_text: { type: 'string', description: '蓝条上的字，{minutes} 会被替换成分钟数。默认「你已经画了 {minutes} 分钟」。' },
      note_text: { type: 'string', description: '图里空白处那行提醒字。默认「无名提醒：你该动一动了」。' },
      tap_text: { type: 'string', description: '框里那行字，整块框都能点。默认「我起来了」。' },
      font_file: { type: 'string', description: '字体文件（.ttf/.otf），只在本进程临时加载；不给就用自带的站酷快乐体。' },
      image_scale: { type: 'integer', description: '图按几倍缩小显示，默认 1（840×400 就按原大小显示）；填 2 就是 420×200。' },
    },
    output: { schema: { type: 'string' }, render: renderText },
    async execute(args) {
      const childArgs = [join(scriptsDir, 'rest_reminder.py'), '--minutes', String(args.minutes ?? 120)]
      if (args.soft === true) childArgs.push('--soft')
      if (args.apps) childArgs.push('--apps', String(args.apps))
      if (args.image) childArgs.push('--image', String(args.image))
      if (args.title_text) childArgs.push('--title-text', String(args.title_text))
      if (args.note_text) childArgs.push('--note-text', String(args.note_text))
      if (args.tap_text) childArgs.push('--tap-text', String(args.tap_text))
      if (args.font_file) childArgs.push('--font-file', String(args.font_file))
      if (args.image_scale) childArgs.push('--image-scale', String(args.image_scale))
      const child = spawn(python.cmd, [...python.pre, ...childArgs], { detached: true, stdio: 'ignore', windowsHide: true })
      child.unref()
      const look = args.image ? `，弹窗用 ${args.image}` : ''
      return `已启动久坐提醒（pid ${child.pid}），每 ${args.minutes ?? 120} 分钟一次${args.soft === true ? '，软提醒' : '，强制提醒'}${look}。要停就用 paint_rest_stop（已经有一个在跑时不会再开第二个）。`
    },
  })

  const canvasTool = defineTool({
    name: 'paint_canvas_check',
    description:
      '不用导出：直接截取画图软件窗口里的画布，跑一遍漏色与断口检查，并把圈图存到临时目录。适合“画完了，帮我看一眼”这种用法。注意：扫之前让用户把浮动面板（图层、笔刷等）收起来或拖出画布，否则面板会被当成画面内容误报；灰底、彩底会自动识别，白底也照旧。',
    timeoutMs: 180000,
    parameters: {
      app: { type: 'string', description: '进程名片段，默认 hsjpro（画世界 Pro）。' },
      min_area: { type: 'integer', description: '漏色斑点最小像素，默认 30。' },
      max_break: { type: 'integer', description: '线头相距多少像素算断口，默认 40（画布截图是屏幕尺度，宁可多圈）。' },
    },
    output: { schema: { type: 'string' }, render: renderText },
    async execute(args) {
      const outDir = join(os.tmpdir(), 'paint-live')
      const r = runPy(python, 'canvas_check.py', [
        '--app', String(args.app ?? 'hsjpro'),
        '--min-area', String(args.min_area ?? 30),
        '--max-break', String(args.max_break ?? 40),
        '--out', outDir,
      ])
      if (r.code !== 0) return `截图检查失败（退出码 ${r.code}）：${r.stderr.slice(0, 800)}`
      try {
        const d = JSON.parse(r.stdout.trim().split('\n').pop())
        if (!d.ok) return `没跑成：${d.error}`
        const g = d.gap
        const b = d.breaks
        return [
          `窗口：${d.window.title}`,
          `画布区域：${d.canvas_box.join(', ')}`,
          `漏色：洞 ${g.transparent_holes} 处，白缝 ${g.white_gaps} 处，浅缝 ${g.light_seams ?? 0} 处`,
          `断口：端点 ${b.line_endpoints} 个，疑似 ${b.suspect_breaks} 处，填色漏出 ${b.leaks ?? 0} 处`,
          `圈图：${g.out}`,
        ].join('\n')
      } catch (e) {
        return `结果解析失败：${String(e)}\n${r.stdout.slice(0, 600)}`
      }
    },
  })

  const restStopTool = defineTool({
    name: 'paint_rest_stop',
    description:
      '停掉正在跑的久坐提醒（同一个脚本只允许跑一个，重复启动不会再开第二个）。',
    timeoutMs: 20000,
    parameters: {},
    output: { schema: { type: 'string' }, render: renderText },
    async execute() {
      const r = runPy(python, 'rest_reminder.py', ['--stop'], 15000)
      const text = (r.stdout || '').trim() || (r.stderr || '').trim()
      return text || `停掉提醒失败（退出码 ${r.code}）`
    },
  })

  ctx.effect(function* () {
    yield ctx.tools.register(gapTool)
    yield ctx.tools.register(breaksTool)
    yield ctx.tools.register(restTool)
    yield ctx.tools.register(restStopTool)
    yield ctx.tools.register(canvasTool)
  })
}

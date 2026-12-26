import {channels, find, state as s, log, writeCoalesced} from './store'
import {chart, line, text, grid, trail} from '../plugins/common'
import {fmt, esc, toast} from '../components/ModalToast'
import type {ChannelSnapshot, PluginAPI, WatchVar} from './types'

export const PLUGIN_SDK_VERSION = '2.8.0'

function isMmio(addr: string): boolean {
  const n = parseInt(addr, 16)
  return (n >= 0x40000000 && n < 0x60000000) || n >= 0xE0000000
}

function findChannel(idOrName: string) {
  if (!idOrName) return undefined
  const low = idOrName.toLowerCase()
  const all = channels()
  return (
    all.find((c) => c.chId.toLowerCase() === low) ||
    all.find((c) => c.uid === idOrName) ||
    all.find((c) => c.name === idOrName) ||
    all.find((c) => c.name.toLowerCase() === low)
  )
}

function toSnapshot(c: ReturnType<typeof channels>[number]): ChannelSnapshot {
  const isStream = !('spec' in c)
  const w = isStream ? undefined : (c as WatchVar)
  const latestVal =
    c.lastCalc !== undefined && Number.isFinite(c.lastCalc)
      ? c.lastCalc
      : c.buf.count > 0
        ? c.buf.at()
        : NaN
  const writable = !!w && w.spec.access !== 'read-only' && !w.spec.stale && !isMmio(w.spec.address)
  return {
    chId: c.chId,
    name: c.name,
    color: c.color,
    unit: c.unit || '',
    value: latestVal,
    min: c.min,
    max: c.max,
    isStream,
    writable,
    address: w?.spec.address,
    type: w?.spec.type,
  }
}

export const PLUGIN_THEME = {
  bg: '#1e1f22',
  panel: '#2b2d30',
  elevated: '#26282e',
  border: '#393b40',
  borderStrong: '#4e5157',
  text: '#dfe1e5',
  textSecondary: '#bcbec4',
  textMuted: '#868a91',
  blue: '#3574f0',
  blueSoft: '#548af7',
  green: '#6aab73',
  orange: '#e09953',
  cyan: '#2aacb8',
  red: '#db5c5c',
  purple: '#c77dbb',
  palette: ['#56a8f5', '#6aab73', '#e09953', '#db5c5c', '#c77dbb', '#2aacb8', '#d5b778', '#86a5ff'],
}

export function createPluginApi(markDirty: () => void): PluginAPI {
  const api: PluginAPI = {
    sdkVersion: PLUGIN_SDK_VERSION,
    channels: () => channels().map(toSnapshot),
    find: (idOrName: string) => {
      const c = findChannel(idOrName)
      return c ? toSnapshot(c) : undefined
    },
    latest: (idOrName: string) => {
      const c = findChannel(idOrName)
      if (!c) return NaN
      if (c.lastCalc !== undefined && Number.isFinite(c.lastCalc)) return c.lastCalc
      return c.buf.count > 0 ? c.buf.at() : NaN
    },
    history: (idOrName: string, maxPoints = 500) => {
      const c = findChannel(idOrName)
      if (!c || c.buf.count === 0) return []
      const limit = Math.max(1, Math.min(20000, Math.floor(maxPoints)))
      const start = Math.max(c.buf.first, c.buf.count - limit)
      const out: {t: number; v: number}[] = []
      for (let i = start; i < c.buf.count; i++) {
        out.push({t: c.buf.time(i), v: c.buf.at(i)})
      }
      return out
    },
    range: (idOrName: string, spanSec: number) => {
      const c = findChannel(idOrName)
      if (!c || c.buf.count === 0 || !(spanSec > 0)) return []
      const endT = c.buf.time()
      const startT = endT - spanSec
      const out: {t: number; v: number}[] = []
      for (let i = c.buf.lower(startT); i < c.buf.count; i++) {
        const t = c.buf.time(i)
        if (t > endT) break
        out.push({t, v: c.buf.at(i)})
      }
      return out
    },
    write: (idOrName: string, value: number, immediate = true) => {
      const low = idOrName.toLowerCase()
      const w =
        s.watch.find((c) => c.chId.toLowerCase() === low) ||
        s.watch.find((c) => c.uid === idOrName) ||
        s.watch.find((c) => c.name === idOrName) ||
        s.watch.find((c) => c.name.toLowerCase() === low)
      if (!w) throw new Error(`未找到可写监视变量: ${idOrName}`)
      if (w.spec.access === 'read-only' || w.spec.stale || isMmio(w.spec.address)) {
        throw new Error(`变量 ${w.name} 为只读、已失效或受保护的 MMIO 地址`)
      }
      return writeCoalesced(w, value, immediate)
    },
    dataVersion: () => s.dataVersion,
    status: () => ({
      online: s.online,
      driver: s.driver,
      targetState: s.targetState,
      sampling: s.sampling,
      stream: s.stream,
      actualWatchHz: s.actualWatchHz,
      actualStreamHz: s.actualStreamHz,
    }),
    chart,
    draw: {line, text, grid, trail},
    fmt,
    esc,
    markDirty,
    toast: (msg: string, error = false) => toast(msg, error),
    log: (msg: string) => log(`[Plugin] ${msg}`, 0),
    theme: PLUGIN_THEME,
  }
  window.CortexScope = {sdkVersion: PLUGIN_SDK_VERSION, api}
  return api
}

export const AGENT_PLUGIN_PROMPT = `# CortexScope Studio v2.8.0 外部插件开发规范

请为 CortexScope Studio 编写一个**单文件原生 ES Module (.js)** 插件，保存至：
\`~/.cortexscope/plugins/<your_plugin>.js\`
（免编译、免重启，放入后在侧边栏「工作区插件」→「重载」即可加载，或直接点击「导入 .js」）。

## 最小可用模板
\`\`\`js
export default {
  kind: 'my_plugin',              // 唯一标识：2~48 位字母/数字/_/-，不能与内置重名
  title: 'My Plugin · 示例面板',
  description: '一句话描述插件功能',
  version: '1.0.0',
  continuousRender: false,        // 若有阻尼动画/定时刷新可设为 true
  iconSvg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/></svg>',
  create(root, cfg, api) {
    const {tools, pick, field, life} = api.chart(root, cfg)
    return life(
      () => {
        tools.innerHTML = pick('src', 0, '通道') + field('scale', '倍率', 1)
      },
      (c, w, h) => {
        const v = api.latest(cfg.src)
        const scale = Number(cfg.scale ?? 1)
        api.draw.grid(c, w, h)
        api.draw.text(c, Number.isFinite(v) ? api.fmt(v * scale) : '等待数据…', w / 2, h / 2, api.theme.text, 'center', 24)
      }
    )
  },
}
\`\`\`

## Runtime API（\`create(root, cfg, api)\` 的第 3 个参数）
- 数据读取：
  - \`api.channels()\` -> \`ChannelSnapshot[]\`（含 \`chId, name, color, unit, value, min, max, isStream, writable\`）
  - \`api.find(idOrName)\` -> 单个通道快照或 \`undefined\`
  - \`api.latest(idOrName)\` -> 最新计算值 \`number\`（无数据返回 \`NaN\`）
  - \`api.history(idOrName, maxPoints = 500)\` -> \`{t, v}[]\`
  - \`api.range(idOrName, spanSec)\` -> \`{t, v}[]\`
- 写入参数：\`api.write(idOrName, value, immediate = true)\` -> \`'sent' | 'queued'\`（自动拒绝只读/MMIO/ST 流）
- 状态与刷新：\`api.status()\`、\`api.dataVersion()\`、\`api.markDirty()\`
- 绘图与工具：\`api.chart(root, cfg)\`（自动处理工具栏、通道下拉框、DPR 自适应 Canvas 和生命周期）、\`api.draw.{line,text,grid,trail}\`、\`api.fmt(n, d)\`、\`api.esc(s)\`、\`api.toast(msg, err)\`、\`api.log(msg)\`、\`api.theme\`

## 约束
1. 必须为纯浏览器 ESM，**禁止** \`import\` npm 包或外部 CDN（100% 离线运行）。
2. 所有用户配置保存在 \`cfg\`（键值对为字符串）中，随工作区自动持久化。
3. 风格遵循 JetBrains CLion New UI Dark（使用 \`api.theme\` 配色）。
4. 完整类型声明与示例见应用目录下的 \`plugin_sdk/cortexscope-plugin.d.ts\` 和 \`plugin_sdk/examples/bldc_duty_monitor.js\`。
`

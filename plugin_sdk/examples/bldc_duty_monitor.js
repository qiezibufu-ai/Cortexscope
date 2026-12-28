// SPDX-License-Identifier: MIT
/**
 * CortexScope Studio v2.8.0 — Example External Runtime Plugin
 * BLDC 3-Phase Duty Vector Monitor
 *
 * Install: copy this file to ~/.cortexscope/plugins/bldc_duty_monitor.js
 *          or click "导入 .js" in Sidebar -> 工作区插件.
 */

export default {
  kind: 'bldc_duty_monitor',
  title: 'BLDC Duty · 三相矢量',
  description: '实时呈现 U/V/W 三相占空比与合成矢量',
  version: '1.0.0',
  author: 'CortexScope SDK',
  continuousRender: false,
  iconSvg:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
    '<circle cx="12" cy="12" r="9"/>' +
    '<line x1="12" y1="12" x2="12" y2="5"/>' +
    '<line x1="12" y1="12" x2="6" y2="16"/>' +
    '<line x1="12" y1="12" x2="18" y2="16"/>' +
    '</svg>',

  create(root, cfg, api) {
    const {tools, pick, field, life} = api.chart(root, cfg)
    const phases = [
      {key: 'u', label: 'U', angle: Math.PI / 2, color: api.theme.red},
      {key: 'v', label: 'V', angle: Math.PI / 2 + (2 * Math.PI) / 3, color: api.theme.green},
      {key: 'w', label: 'W', angle: Math.PI / 2 + (4 * Math.PI) / 3, color: api.theme.blueSoft},
    ]

    return life(
      () => {
        tools.innerHTML =
          pick('u', 0, 'U') +
          pick('v', 1, 'V') +
          pick('w', 2, 'W') +
          field('maxDuty', '满量程', 100)
      },
      (c, w, h) => {
        const maxDuty = Math.max(1e-6, Number(cfg.maxDuty ?? 100) || 100)
        const cx = w / 2
        const cy = h / 2
        const r = Math.max(24, Math.min(cx, cy) - 34)

        // Outer ring and reference circles
        c.strokeStyle = api.theme.borderStrong
        c.lineWidth = 2
        c.beginPath()
        c.arc(cx, cy, r, 0, Math.PI * 2)
        c.stroke()

        c.strokeStyle = api.theme.border
        c.lineWidth = 1
        c.beginPath()
        c.arc(cx, cy, r * 0.5, 0, Math.PI * 2)
        c.stroke()

        let sumX = 0
        let sumY = 0
        let hasAny = false

        for (let i = 0; i < phases.length; i++) {
          const ph = phases[i]
          const raw = api.latest(cfg[ph.key])
          const val = Number.isFinite(raw) ? raw : 0
          if (Number.isFinite(raw)) hasAny = true
          const norm = Math.max(0, Math.min(1, Math.abs(val) / maxDuty))

          // Axis guide
          const ax = cx + Math.cos(ph.angle) * r
          const ay = cy - Math.sin(ph.angle) * r
          c.save()
          c.setLineDash([4, 4])
          api.draw.line(c, api.theme.borderStrong, cx, cy, ax, ay, 1)
          c.restore()

          // Phase vector
          const vx = cx + Math.cos(ph.angle) * r * norm
          const vy = cy - Math.sin(ph.angle) * r * norm
          sumX += Math.cos(ph.angle) * norm
          sumY -= Math.sin(ph.angle) * norm

          api.draw.line(c, ph.color, cx, cy, vx, vy, 4)
          c.beginPath()
          c.arc(vx, vy, 4.5, 0, Math.PI * 2)
          c.fillStyle = ph.color
          c.fill()

          const lx = cx + Math.cos(ph.angle) * (r + 18)
          const ly = cy - Math.sin(ph.angle) * (r + 18) + 4
          api.draw.text(c, `${ph.label}: ${api.fmt(val, 1)}`, lx, ly, ph.color, 'center', 11)
        }

        // Resultant stator vector
        const mag = Math.min(1, Math.hypot(sumX, sumY))
        const rx = cx + sumX * r * (mag > 0 ? mag / Math.hypot(sumX, sumY) : 0)
        const ry = cy + sumY * r * (mag > 0 ? mag / Math.hypot(sumX, sumY) : 0)
        api.draw.line(c, api.theme.orange, cx, cy, rx, ry, 2.5)
        c.beginPath()
        c.arc(cx, cy, 4, 0, Math.PI * 2)
        c.fillStyle = api.theme.text
        c.fill()

        if (!hasAny) {
          api.draw.text(c, '选择 U/V/W 通道等待数据…', cx, h - 10, api.theme.textMuted, 'center', 11)
        } else {
          api.draw.text(c, `|Vsum| ${api.fmt(mag * 100, 1)}%`, 10, 18, api.theme.orange, 'left', 11)
        }
      }
    )
  },
}

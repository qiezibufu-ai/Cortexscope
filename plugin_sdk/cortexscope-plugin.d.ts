// SPDX-License-Identifier: MIT
/**
 * CortexScope Studio v2.8.0 — Runtime Plugin SDK TypeScript Declarations
 *
 * External plugins are single-file native ES modules (.js / .mjs) placed in:
 *   ~/.cortexscope/plugins/<name>.js
 *
 * No build step, bundler, or external CDN is required.
 */

export type PluginConfig = Record<string, string>

export interface ChannelSnapshot {
  chId: string
  name: string
  color: string
  unit: string
  value: number
  min: number
  max: number
  isStream: boolean
  writable: boolean
  address?: string
  type?: string
}

export interface TimePoint {
  t: number
  v: number
}

export interface PluginStatusSnapshot {
  online: boolean
  driver: string
  targetState: string
  sampling: boolean
  stream: string
  actualWatchHz: number
  actualStreamHz: number
}

export interface PluginChartHandle {
  tools: HTMLElement
  canvas: HTMLCanvasElement
  pick: (key: string, index?: number, label?: string, optional?: boolean) => string
  field: (key: string, label: string, value: number | string) => string
  select: (key: string, values: (number | string)[]) => string
  life: (
    setup: () => void,
    draw: (ctx: CanvasRenderingContext2D, width: number, height: number) => void,
    onChange?: (key: string) => void
  ) => PluginInstance
}

export interface PluginTheme {
  bg: string
  panel: string
  elevated: string
  border: string
  borderStrong: string
  text: string
  textSecondary: string
  textMuted: string
  blue: string
  blueSoft: string
  green: string
  orange: string
  cyan: string
  red: string
  purple: string
  palette: string[]
}

export interface PluginAPI {
  sdkVersion: string
  channels(): ChannelSnapshot[]
  find(idOrName: string): ChannelSnapshot | undefined
  latest(idOrName: string): number
  history(idOrName: string, maxPoints?: number): TimePoint[]
  range(idOrName: string, spanSec: number): TimePoint[]
  write(idOrName: string, value: number, immediate?: boolean): 'sent' | 'queued'
  dataVersion(): number
  status(): PluginStatusSnapshot
  chart(root: HTMLElement, cfg: PluginConfig): PluginChartHandle
  draw: {
    line(ctx: CanvasRenderingContext2D, color: string, x1: number, y1: number, x2: number, y2: number, width?: number): void
    text(ctx: CanvasRenderingContext2D, str: string, x: number, y: number, color?: string, align?: CanvasTextAlign, size?: number): void
    grid(ctx: CanvasRenderingContext2D, width: number, height: number): void
    trail(ctx: CanvasRenderingContext2D, points: number[][], color: string): void
  }
  fmt(n: number, digits?: number): string
  esc(v: unknown): string
  markDirty(): void
  toast(message: string, isError?: boolean): void
  log(message: string): void
  theme: PluginTheme
}

export interface PluginInstance {
  onInit?(): void
  onChannelsChanged?(): void
  onRender?(): void
  onResize?(): void
  onDestroy?(): void
}

export interface CortexScopePluginManifest {
  /** Unique ID matching /^[a-zA-Z0-9_-]{2,48}$/ (must not collide with built-in plugins: monitor, scope, vector, xy, fft, tuner, gauge). */
  kind: string
  /** Display name shown in sidebar and window title bar. */
  title: string
  /** Short one-line description. */
  description: string
  /** Optional semantic version string. */
  version?: string
  /** Optional author name. */
  author?: string
  /** Optional sanitized inline SVG icon (recommended 24x24 viewBox). */
  iconSvg?: string
  /** Set true if the plugin animates continuously even when no new sample arrives. */
  continuousRender?: boolean
  create(root: HTMLElement, cfg: PluginConfig, api: PluginAPI): PluginInstance
}

declare global {
  interface Window {
    CortexScope?: {
      sdkVersion: string
      api: PluginAPI
    }
  }
}

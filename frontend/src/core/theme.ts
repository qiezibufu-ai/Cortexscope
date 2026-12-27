import {emit, recolorChannels} from './store'

export type ThemeId = 'dark' | 'light' | 'darcula' | 'nord'

export interface ChromeColors {
  bg: number
  border: number
  hover: number
  pressed: number
  glyph: number
  glyphInactive: number
}

export interface ThemePalette {
  bg: string
  grid: string
  gridMid: string
  hudBg: string
  panel: string
  elevated: string
  border: string
  borderStrong: string
  text: string
  textSecondary: string
  textMuted: string
  blue: string
  blueSoft: string
  blueFill: string
  green: string
  greenSoft: string
  orange: string
  orangeSoft: string
  cyan: string
  red: string
  purple: string
  palette: string[]
}

export interface ThemeMeta {
  id: ThemeId
  label: string
  desc: string
  isDark: boolean
  swatches: [string, string, string]
  chrome: ChromeColors
  colors: ThemePalette
}

export const THEMES: ThemeMeta[] = [
  {
    id: 'dark',
    label: 'JetBrains Dark',
    desc: 'CLion New UI 默认深色主题',
    isDark: true,
    swatches: ['#1e1f22', '#2b2d30', '#3574f0'],
    chrome: {
      bg: 0x2b2d30,
      border: 0x393b40,
      hover: 0x393b40,
      pressed: 0x43454a,
      glyph: 0xbcbec4,
      glyphInactive: 0x787b82,
    },
    colors: {
      bg: '#1e1f22',
      grid: '#2b2d30',
      gridMid: '#3c3f41',
      hudBg: '#2b2d30f0',
      panel: '#2b2d30',
      elevated: '#26282e',
      border: '#393b40',
      borderStrong: '#4e5157',
      text: '#dfe1e5',
      textSecondary: '#bcbec4',
      textMuted: '#868a91',
      blue: '#3574f0',
      blueSoft: '#548af7',
      blueFill: '#3574f02b',
      green: '#6aab73',
      greenSoft: '#6aab7388',
      orange: '#e09953',
      orangeSoft: '#e0995366',
      cyan: '#2aacb8',
      red: '#db5c5c',
      purple: '#c77dbb',
      palette: ['#56a8f5', '#6aab73', '#e09953', '#db5c5c', '#c77dbb', '#2aacb8', '#d5b778', '#86a5ff'],
    },
  },
  {
    id: 'light',
    label: 'JetBrains Light',
    desc: 'CLion New UI 明亮护眼浅色主题',
    isDark: false,
    swatches: ['#ffffff', '#f2f3f5', '#3574f0'],
    chrome: {
      bg: 0xf2f3f5,
      border: 0xd3d5db,
      hover: 0xe3e5ea,
      pressed: 0xd3d6dd,
      glyph: 0x2f333a,
      glyphInactive: 0x8e9299,
    },
    colors: {
      bg: '#ffffff',
      grid: '#eceef2',
      gridMid: '#cfd3dc',
      hudBg: '#f7f8faf0',
      panel: '#f2f3f5',
      elevated: '#ebedf0',
      border: '#d3d5db',
      borderStrong: '#b4b8c2',
      text: '#1f2329',
      textSecondary: '#434852',
      textMuted: '#6f7582',
      blue: '#3574f0',
      blueSoft: '#2560d8',
      blueFill: '#3574f022',
      green: '#2a7b38',
      greenSoft: '#2a7b3866',
      orange: '#b86214',
      orangeSoft: '#b8621455',
      cyan: '#0e7482',
      red: '#c93b3b',
      purple: '#924088',
      palette: ['#1a66d9', '#257d36', '#c26510', '#c93b3b', '#8f3a84', '#0b7a8a', '#9c6e11', '#4852c9'],
    },
  },
  {
    id: 'darcula',
    label: 'Classic Darcula',
    desc: '经典暖灰 IntelliJ Darcula 风格',
    isDark: true,
    swatches: ['#2b2b2b', '#3c3f41', '#589df6'],
    chrome: {
      bg: 0x3c3f41,
      border: 0x515151,
      hover: 0x4c5052,
      pressed: 0x575b5e,
      glyph: 0xbababa,
      glyphInactive: 0x7e7e7e,
    },
    colors: {
      bg: '#2b2b2b',
      grid: '#343638',
      gridMid: '#4b4e50',
      hudBg: '#3c3f41f0',
      panel: '#3c3f41',
      elevated: '#313335',
      border: '#515151',
      borderStrong: '#646464',
      text: '#dadada',
      textSecondary: '#bbbbbb',
      textMuted: '#888888',
      blue: '#4a88c7',
      blueSoft: '#6897bb',
      blueFill: '#4a88c72e',
      green: '#6a8759',
      greenSoft: '#6a875988',
      orange: '#cc7832',
      orangeSoft: '#cc783266',
      cyan: '#46a2b8',
      red: '#bc3f3c',
      purple: '#9876aa',
      palette: ['#6897bb', '#6a8759', '#cc7832', '#d25252', '#9876aa', '#46a2b8', '#ffc66d', '#8da6ce'],
    },
  },
  {
    id: 'nord',
    label: 'Arctic Nord',
    desc: '清冷低饱和度极光蓝灰主题',
    isDark: true,
    swatches: ['#242933', '#2e3440', '#88c0d0'],
    chrome: {
      bg: 0x2e3440,
      border: 0x434c5e,
      hover: 0x3b4252,
      pressed: 0x434c5e,
      glyph: 0xd8dee9,
      glyphInactive: 0x7a8599,
    },
    colors: {
      bg: '#242933',
      grid: '#2e3440',
      gridMid: '#434c5e',
      hudBg: '#2e3440f0',
      panel: '#2e3440',
      elevated: '#292f3b',
      border: '#3b4252',
      borderStrong: '#4c566a',
      text: '#eceff4',
      textSecondary: '#d8dee9',
      textMuted: '#8c96ab',
      blue: '#5e81ac',
      blueSoft: '#88c0d0',
      blueFill: '#88c0d02b',
      green: '#a3be8c',
      greenSoft: '#a3be8c88',
      orange: '#d08770',
      orangeSoft: '#d0877066',
      cyan: '#88c0d0',
      red: '#bf616a',
      purple: '#b48ead',
      palette: ['#88c0d0', '#a3be8c', '#d08770', '#bf616a', '#b48ead', '#8fbcbb', '#ebcb8b', '#81a1c1'],
    },
  },
]

const STORAGE_KEY = 'cortexscope.theme'
const VALID_IDS = new Set<string>(THEMES.map((t) => t.id))

let currentId: ThemeId = 'dark'

/** Live mutable theme palette object shared across built-in canvas plugins & external PluginAPI. */
export const themeColors: ThemePalette = {
  ...THEMES[0].colors,
  palette: [...THEMES[0].colors.palette],
}

export function getThemeMeta(id: ThemeId = currentId): ThemeMeta {
  return THEMES.find((t) => t.id === id) || THEMES[0]
}

export function getThemeId(): ThemeId {
  return currentId
}

export function syncNativeChromeTheme(): void {
  const meta = getThemeMeta(currentId)
  const fn = window.pywebview?.api?.set_theme
  if (!fn) return
  const c = meta.chrome
  void fn(meta.isDark, c.bg, c.border, c.hover, c.pressed, c.glyph, c.glyphInactive)
}

export function applyTheme(id: ThemeId, persist = true): void {
  const meta = getThemeMeta(id)
  currentId = meta.id
  const root = document.documentElement
  root.classList.add('theme-switching')
  root.dataset.theme = meta.id
  root.style.colorScheme = meta.isDark ? 'dark' : 'light'
  void root.offsetWidth
  root.classList.remove('theme-switching')
  if (persist) {
    try {
      localStorage.setItem(STORAGE_KEY, meta.id)
    } catch {
      // Ignore storage errors in restricted contexts
    }
  }
  Object.assign(themeColors, meta.colors, {palette: [...meta.colors.palette]})
  recolorChannels(meta.colors.palette)
  syncNativeChromeTheme()
  emit('theme')
  emit('channels')
}

export function initTheme(): void {
  let saved = 'dark'
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (raw && VALID_IDS.has(raw)) saved = raw
  } catch {
    // Ignore storage errors
  }
  applyTheme(saved as ThemeId, false)
}

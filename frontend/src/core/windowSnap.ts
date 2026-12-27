export interface Rect {
  x: number
  y: number
  w: number
  h: number
}

export interface SnapLayoutLike extends Rect {
  fold?: boolean
  max?: boolean
}

export interface SnapPreset {
  id: string
  label: string
  slots: Rect[]
}

export interface EdgeSnapResult {
  rect: Rect
  presetId?: string
  slotIndex?: number
  maximize?: boolean
}

export interface Seam<T extends SnapLayoutLike = SnapLayoutLike> {
  axis: 'v' | 'h'
  pos: number
  start: number
  end: number
  before: T[]
  after: T[]
}

export type ResizeDir = 'n' | 's' | 'e' | 'w' | 'ne' | 'nw' | 'se' | 'sw'

export const MIN_W = 16
export const MIN_H = 16
export const SEAM_EPS = 1.5
export const SNAP_MAGNET = 1.2

export const SNAP_PRESETS: SnapPreset[] = [
  {
    id: 'split-2',
    label: '双栏 50 / 50',
    slots: [
      { x: 0, y: 0, w: 50, h: 100 },
      { x: 50, y: 0, w: 50, h: 100 },
    ],
  },
  {
    id: 'split-wide',
    label: '主副 66 / 34',
    slots: [
      { x: 0, y: 0, w: 66, h: 100 },
      { x: 66, y: 0, w: 34, h: 100 },
    ],
  },
  {
    id: 'split-3-right',
    label: '左一右二',
    slots: [
      { x: 0, y: 0, w: 50, h: 100 },
      { x: 50, y: 0, w: 50, h: 50 },
      { x: 50, y: 50, w: 50, h: 50 },
    ],
  },
  {
    id: 'split-3-left',
    label: '左二右一',
    slots: [
      { x: 0, y: 0, w: 64, h: 50 },
      { x: 0, y: 50, w: 64, h: 50 },
      { x: 64, y: 0, w: 36, h: 100 },
    ],
  },
  {
    id: 'grid-2x2',
    label: '四象限 2×2',
    slots: [
      { x: 0, y: 0, w: 50, h: 50 },
      { x: 50, y: 0, w: 50, h: 50 },
      { x: 0, y: 50, w: 50, h: 50 },
      { x: 50, y: 50, w: 50, h: 50 },
    ],
  },
  {
    id: 'cols-3',
    label: '三等分列',
    slots: [
      { x: 0, y: 0, w: 33.333, h: 100 },
      { x: 33.333, y: 0, w: 33.334, h: 100 },
      { x: 66.667, y: 0, w: 33.333, h: 100 },
    ],
  },
]

export function detectEdgeSnap(
  relX: number,
  relY: number,
  stageW: number,
  stageH: number,
  suppressTopMaximize: boolean,
): EdgeSnapResult | null {
  if (stageW <= 0 || stageH <= 0) return null

  const cornerH = stageH * 0.22
  if (relX <= 18) {
    if (relY <= cornerH) {
      return { rect: { x: 0, y: 0, w: 50, h: 50 }, presetId: 'grid-2x2', slotIndex: 0 }
    }
    if (relY >= stageH - cornerH) {
      return { rect: { x: 0, y: 50, w: 50, h: 50 }, presetId: 'grid-2x2', slotIndex: 2 }
    }
    return { rect: { x: 0, y: 0, w: 50, h: 100 }, presetId: 'split-2', slotIndex: 0 }
  }

  if (relX >= stageW - 18) {
    if (relY <= cornerH) {
      return { rect: { x: 50, y: 0, w: 50, h: 50 }, presetId: 'grid-2x2', slotIndex: 1 }
    }
    if (relY >= stageH - cornerH) {
      return { rect: { x: 50, y: 50, w: 50, h: 50 }, presetId: 'grid-2x2', slotIndex: 3 }
    }
    return { rect: { x: 50, y: 0, w: 50, h: 100 }, presetId: 'split-2', slotIndex: 1 }
  }

  if (!suppressTopMaximize && relY <= 14) {
    return { rect: { x: 0, y: 0, w: 100, h: 100 }, maximize: true }
  }

  if (relY >= stageH - 14) {
    return { rect: { x: 0, y: 50, w: 100, h: 50 } }
  }

  return null
}

interface RawPair<T extends SnapLayoutLike> {
  a: T
  b: T
  pos: number
  spanStart: number
  spanEnd: number
}

function buildAxisSeams<T extends SnapLayoutLike>(visible: T[], axis: 'v' | 'h'): Seam<T>[] {
  const pairs: RawPair<T>[] = []
  const isV = axis === 'v'

  for (let i = 0; i < visible.length; i++) {
    const a = visible[i]
    const aStart = isV ? a.x : a.y
    const aSize = isV ? a.w : a.h
    const aEnd = aStart + aSize
    const aSpan0 = isV ? a.y : a.x
    const aSpan1 = aSpan0 + (isV ? a.h : a.w)

    for (let j = 0; j < visible.length; j++) {
      if (i === j) continue
      const b = visible[j]
      const bStart = isV ? b.x : b.y
      if (!(aStart + SEAM_EPS < bStart)) continue
      if (Math.abs(aEnd - bStart) > SEAM_EPS) continue

      const bSpan0 = isV ? b.y : b.x
      const bSpan1 = bSpan0 + (isV ? b.h : b.w)
      const overlap = Math.min(aSpan1, bSpan1) - Math.max(aSpan0, bSpan0)
      if (overlap < 6) continue

      pairs.push({
        a,
        b,
        pos: (aEnd + bStart) / 2,
        spanStart: Math.max(aSpan0, bSpan0),
        spanEnd: Math.min(aSpan1, bSpan1),
      })
    }
  }

  // Cluster by split coordinate within SEAM_EPS
  pairs.sort((p, q) => p.pos - q.pos)
  const clusters: RawPair<T>[][] = []
  for (const pair of pairs) {
    const last = clusters[clusters.length - 1]
    if (last && Math.abs(pair.pos - last[0].pos) <= SEAM_EPS) {
      last.push(pair)
    } else {
      clusters.push([pair])
    }
  }

  const seams: Seam<T>[] = []
  for (const cluster of clusters) {
    const visited = new Array<boolean>(cluster.length).fill(false)
    for (let i = 0; i < cluster.length; i++) {
      if (visited[i]) continue
      const stack = [i]
      visited[i] = true
      const comp: RawPair<T>[] = []

      while (stack.length) {
        const idx = stack.pop()!
        const cur = cluster[idx]
        comp.push(cur)

        for (let k = 0; k < cluster.length; k++) {
          if (visited[k]) continue
          const other = cluster[k]
          const shareWindow =
            cur.a === other.a || cur.b === other.b || cur.a === other.b || cur.b === other.a
          const touchSpan =
            isV &&
            Math.max(cur.spanStart, other.spanStart) <= Math.min(cur.spanEnd, other.spanEnd) + SEAM_EPS
          if (shareWindow || touchSpan) {
            visited[k] = true
            stack.push(k)
          }
        }
      }

      const beforeSet = new Set<T>()
      const afterSet = new Set<T>()
      let posSum = 0
      let minStart = Infinity
      let maxEnd = -Infinity
      for (const p of comp) {
        beforeSet.add(p.a)
        afterSet.add(p.b)
        posSum += p.pos
        minStart = Math.min(minStart, p.spanStart)
        maxEnd = Math.max(maxEnd, p.spanEnd)
      }

      seams.push({
        axis,
        pos: posSum / comp.length,
        start: minStart,
        end: maxEnd,
        before: Array.from(beforeSet),
        after: Array.from(afterSet),
      })
    }
  }

  return seams
}

export function findSeams<T extends SnapLayoutLike>(items: T[]): Seam<T>[] {
  if (items.some(l => !l.fold && l.max)) return []
  const visible = items.filter(l => !l.fold && !l.max)
  return [...buildAxisSeams(visible, 'v'), ...buildAxisSeams(visible, 'h')]
}

function snapValue(val: number, targets: number[], magnet: boolean): number {
  if (!magnet) return val
  let best = val
  let bestDist = SNAP_MAGNET
  for (const t of targets) {
    const d = Math.abs(val - t)
    if (d <= bestDist) {
      bestDist = d
      best = t
    }
  }
  return best
}

export function applySeamResize<T extends SnapLayoutLike>(
  seam: Seam<T>,
  targetPos: number,
  otherSeams: Seam<T>[],
  magnet = true,
): number {
  const isV = seam.axis === 'v'
  const minSize = isV ? MIN_W : MIN_H
  let minPos = -Infinity
  let maxPos = Infinity

  for (const l of seam.before) {
    const s = isV ? l.x : l.y
    minPos = Math.max(minPos, s + minSize)
  }
  for (const r of seam.after) {
    const end = isV ? r.x + r.w : r.y + r.h
    maxPos = Math.min(maxPos, end - minSize)
  }

  if (minPos > maxPos) return seam.pos

  const targets = [50]
  for (const o of otherSeams) {
    if (o !== seam && o.axis === seam.axis) targets.push(o.pos)
  }

  const pos = Math.min(maxPos, Math.max(minPos, snapValue(targetPos, targets, magnet)))

  for (const l of seam.before) {
    if (isV) l.w = pos - l.x
    else l.h = pos - l.y
  }
  for (const r of seam.after) {
    if (isV) {
      const right = r.x + r.w
      r.x = pos
      r.w = right - pos
    } else {
      const bottom = r.y + r.h
      r.y = pos
      r.h = bottom - pos
    }
  }

  seam.pos = pos
  return pos
}

export function applySingleResize(
  startRect: Rect,
  dir: ResizeDir,
  dxPct: number,
  dyPct: number,
  peers: Rect[],
  magnet = true,
): Rect {
  let left = startRect.x
  let right = startRect.x + startRect.w
  let top = startRect.y
  let bottom = startRect.y + startRect.h

  const xTargets = [0, 50, 100]
  const yTargets = [0, 50, 100]
  for (const p of peers) {
    xTargets.push(p.x, p.x + p.w)
    yTargets.push(p.y, p.y + p.h)
  }

  if (dir.includes('w')) {
    const raw = Math.max(0, Math.min(right - MIN_W, startRect.x + dxPct))
    const snapped = snapValue(raw, xTargets, magnet)
    left = Math.max(0, Math.min(right - MIN_W, snapped))
  }
  if (dir.includes('e')) {
    const raw = Math.min(100, Math.max(left + MIN_W, startRect.x + startRect.w + dxPct))
    const snapped = snapValue(raw, xTargets, magnet)
    right = Math.min(100, Math.max(left + MIN_W, snapped))
  }
  if (dir.includes('n')) {
    const raw = Math.max(0, Math.min(bottom - MIN_H, startRect.y + dyPct))
    const snapped = snapValue(raw, yTargets, magnet)
    top = Math.max(0, Math.min(bottom - MIN_H, snapped))
  }
  if (dir.includes('s')) {
    const raw = Math.min(100, Math.max(top + MIN_H, startRect.y + startRect.h + dyPct))
    const snapped = snapValue(raw, yTargets, magnet)
    bottom = Math.min(100, Math.max(top + MIN_H, snapped))
  }

  return {
    x: left,
    y: top,
    w: right - left,
    h: bottom - top,
  }
}

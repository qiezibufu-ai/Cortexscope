export interface TunerBounds {
  isInt: boolean
  min: number
  max: number
}

export interface TunerRange {
  min: number
  max: number
  step: number
  bounds: TunerBounds
}

export const TUNER_DEFAULTS: Record<string, [number, number, number]> = {
  speed_ref: [0, 4000, 10],
  iq_ref: [-20, 20, 0.1],
  id_ref: [-20, 20, 0.1],
  kp: [0, 10, 0.01],
  ki: [0, 1, 0.001],
  kd: [0, 1, 0.001],
  kp_i: [0, 10, 0.01],
  ki_i: [0, 1, 0.001],
  load_torque: [0, 5, 0.01],
  enable: [0, 1, 1],
}

export function getTypeBounds(spec: { type?: string; size?: number; bitSize?: number }): TunerBounds {
  const t = String(spec.type || 'float').trim().toLowerCase()
  if (t === 'bool' || spec.bitSize === 1) {
    return { isInt: true, min: 0, max: 1 }
  }
  if (/^(u?int|bool)/.test(t) || spec.bitSize !== undefined) {
    const bits = spec.bitSize ?? (spec.size || 4) * 8
    const signed = t.startsWith('i') && spec.bitSize === undefined
    if (bits >= 53) {
      return {
        isInt: true,
        min: signed ? Number.MIN_SAFE_INTEGER : 0,
        max: Number.MAX_SAFE_INTEGER,
      }
    }
    const min = signed ? Math.max(Number.MIN_SAFE_INTEGER, -(2 ** (bits - 1))) : 0
    const max = signed ? Math.min(Number.MAX_SAFE_INTEGER, 2 ** (bits - 1) - 1) : Math.min(Number.MAX_SAFE_INTEGER, 2 ** bits - 1)
    return { isInt: true, min, max }
  }
  if (t === 'double') {
    return { isInt: false, min: -1e308, max: 1e308 }
  }
  return { isInt: false, min: -3.40282346e38, max: 3.40282346e38 }
}

function clamp(v: number, min: number, max: number): number {
  return v < min ? min : v > max ? max : v
}

export function resolveTunerRange(
  spec: { type?: string; size?: number; bitSize?: number },
  name: string,
  currentVal?: number,
  savedRangeStr?: string,
): TunerRange {
  const bounds = getTypeBounds(spec)

  if (savedRangeStr) {
    const parts = savedRangeStr.split(',').map(Number)
    if (parts.length === 3 && parts.every(Number.isFinite) && parts[0] < parts[1] && parts[2] > 0) {
      let [min, max, step] = parts
      if (bounds.isInt) {
        min = clamp(Math.round(min), bounds.min, bounds.max - 1)
        max = clamp(Math.round(max), min + 1, bounds.max)
        step = Math.max(1, Math.round(step))
      } else {
        min = clamp(min, bounds.min, bounds.max)
        max = clamp(max, bounds.min, bounds.max)
        if (min >= max) max = min + 1
      }
      return { min, max, step, bounds }
    }
  }

  const short = name.split(/[.\->:]/).pop() || name
  const preset = TUNER_DEFAULTS[short]
  const hasCur = currentVal !== undefined && Number.isFinite(currentVal)

  if (bounds.isInt) {
    if (preset) {
      const min = clamp(Math.round(preset[0]), bounds.min, bounds.max - 1)
      const max = clamp(Math.round(preset[1]), min + 1, bounds.max)
      const step = Math.max(1, Math.round(preset[2]))
      return { min, max, step, bounds }
    }
    if (bounds.min === 0 && bounds.max <= 255) {
      return { min: 0, max: bounds.max, step: 1, bounds }
    }
    if (bounds.min >= -128 && bounds.max <= 127) {
      return { min: bounds.min, max: bounds.max, step: 1, bounds }
    }
    if (bounds.min === 0) {
      const hi = hasCur && currentVal! > 100 ? Math.min(bounds.max, Math.ceil(currentVal! * 2)) : Math.min(bounds.max, 100)
      return { min: 0, max: hi, step: 1, bounds }
    }
    const span = hasCur && Math.abs(currentVal!) > 100 ? Math.ceil(Math.abs(currentVal!) * 2) : 100
    return {
      min: Math.max(bounds.min, -span),
      max: Math.min(bounds.max, span),
      step: 1,
      bounds,
    }
  }

  if (preset) {
    return { min: preset[0], max: preset[1], step: preset[2], bounds }
  }
  if (hasCur && currentVal! < 0) {
    const span = Math.max(100, Math.ceil(Math.abs(currentVal!) * 2))
    return { min: -span, max: span, step: 0.1, bounds }
  }
  if (hasCur && currentVal! > 100) {
    return { min: 0, max: Math.ceil(currentVal! * 2), step: 0.1, bounds }
  }
  return { min: 0, max: 100, step: 0.1, bounds }
}

export function sanitizeTunerValue(raw: number, range: TunerRange): number {
  let v = clamp(raw, range.min, range.max)
  if (range.bounds.isInt) {
    v = Math.round(v)
  }
  return clamp(v, range.bounds.min, range.bounds.max)
}

export function validateTunerSettings(
  minVal: number,
  maxVal: number,
  stepVal: number,
  bounds: TunerBounds,
  typeLabel: string,
): [number, number, number] {
  if (!Number.isFinite(minVal) || !Number.isFinite(maxVal) || !Number.isFinite(stepVal) || minVal >= maxVal || stepVal <= 0) {
    throw Error('范围或步进无效')
  }
  if (minVal < bounds.min || maxVal > bounds.max) {
    throw Error(`范围超出 ${typeLabel} 合法区间 [${bounds.min}, ${bounds.max}]`)
  }
  if (bounds.isInt && (!Number.isInteger(minVal) || !Number.isInteger(maxVal) || !Number.isInteger(stepVal) || stepVal < 1)) {
    throw Error(`${typeLabel} 为整数类型，范围与步进必须为整数且步进 ≥ 1`)
  }
  return [minVal, maxVal, stepVal]
}

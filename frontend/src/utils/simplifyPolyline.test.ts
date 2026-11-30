import { describe, expect, it } from 'vitest'

import { pixelSimplifyBudget, simplifyPolyline } from './simplifyPolyline'

describe('simplifyPolyline', () => {
  it('短折线原样返回', () => {
    const points = [[0, 0], [1, 0.001], [2, 0]]
    expect(simplifyPolyline(points, 100, 3000)).toBe(points)
  })

  it('共线点被抽掉,首尾保留', () => {
    const points = Array.from({ length: 5000 }, (_value, index) => [index, 0])
    const kept = simplifyPolyline(points, 0.1, 3000)
    expect(kept).toEqual([[0, 0], [4999, 0]])
  })

  it('超过 epsilon 的拐点保留', () => {
    const points = Array.from({ length: 4000 }, (_value, index) => [index, 0])
    points[2000] = [2000, 5]
    const kept = simplifyPolyline(points, 0.5, 3000)
    expect(kept).toContainEqual([2000, 5])
    expect(kept[0]).toEqual([0, 0])
    expect(kept[kept.length - 1]).toEqual([3999, 0])
  })

  it('epsilon 非正时不动', () => {
    const points = Array.from({ length: 4000 }, (_value, index) => [index, 0])
    expect(simplifyPolyline(points, 0, 3000)).toBe(points)
  })
})

describe('pixelSimplifyBudget', () => {
  it('布局未知时精确回退旧口径', () => {
    expect(pixelSimplifyBudget({
      pixelLength: 0, pxPerUnit: 0, fallbackThreshold: 1500,
      fallbackEpsilon: 0.5,
    })).toEqual({ threshold: 1500, epsilon: 0.5 })
  })

  it('小画布:阈值小、容差大(多抽)', () => {
    // 100×60 单位的图,画在 320px 宽的面板上 → 约 3.2 px/单位
    const budget = pixelSimplifyBudget({
      pixelLength: Math.hypot(100, 60) * 3.2, pxPerUnit: 3.2,
      fallbackEpsilon: 0.5,
    })
    expect(budget.threshold).toBe(Math.ceil(2 * Math.hypot(100, 60) * 3.2))
    expect(budget.epsilon).toBeCloseTo(0.4 / 3.2, 9)
  })

  it('大画布:阈值大、容差小(保细节)', () => {
    const small = pixelSimplifyBudget({
      pixelLength: Math.hypot(100, 60) * 3.2, pxPerUnit: 3.2,
      fallbackEpsilon: 0.5,
    })
    const big = pixelSimplifyBudget({
      pixelLength: Math.hypot(100, 60) * 16, pxPerUnit: 16,
      fallbackEpsilon: 0.5,
    })
    expect(big.threshold).toBeGreaterThan(small.threshold)
    expect(big.epsilon).toBeLessThan(small.epsilon)
  })

  it('阈值有下限(极小的画布也不会把短折线当"过密")', () => {
    expect(pixelSimplifyBudget({
      pixelLength: 4, pxPerUnit: 0.1, fallbackEpsilon: 0.5,
    }).threshold).toBe(64)
  })
})

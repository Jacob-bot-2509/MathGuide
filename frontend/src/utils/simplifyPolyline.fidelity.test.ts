/** C6 抽稀的保真验证:不只看"点少了",还要证"形没变"。
 *
 * - 合成密集折线:抽稀后与原始折线的最大偏差必须 ≤ epsilon(RDP 的构造性保证);
 * - 真实图解曲线:用课上/评测里真实的图解数据跑一遍,记录今天是否真的会触发;
 * - 顺手量化"把阈值降到 2000 会省多少点、偏多少"——给阈值定值作依据。
 */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { describe, expect, it } from 'vitest'

import { pixelSimplifyBudget, simplifyPolyline } from './simplifyPolyline'

/** 点 p 到折线 polyline 的最短距离(独立实现,不用被测代码)。 */
function deviationOf(polyline: number[][], p: number[]): number {
  let best = Number.POSITIVE_INFINITY
  for (let index = 0; index + 1 < polyline.length; index += 1) {
    const [x1, y1] = polyline[index]
    const [x2, y2] = polyline[index + 1]
    const dx = x2 - x1
    const dy = y2 - y1
    const lengthSq = dx * dx + dy * dy
    let t = 0
    if (lengthSq > 0) {
      t = Math.max(0, Math.min(1,
        ((p[0] - x1) * dx + (p[1] - y1) * dy) / lengthSq))
    }
    best = Math.min(best, Math.hypot(p[0] - (x1 + t * dx), p[1] - (y1 + t * dy)))
  }
  return best
}

function maxDeviation(original: number[][], simplified: number[][]): number {
  let worst = 0
  for (const point of original) {
    worst = Math.max(worst, deviationOf(simplified, point))
  }
  return worst
}

function loadRealCurve(): number[][] | null {
  const path = join(
    __dirname, '..', '..', '..',
    'docs', 'reports', 'diagram-capability', 'round5', 'fidelity', 'diagrams',
    't6-fourier-square.json')
  try {
    const data = JSON.parse(readFileSync(path, 'utf-8')) as {
      shapes?: Array<{ kind?: string; points?: number[][] }>
    }
    const curves = (data.shapes ?? []).filter(
      (shape) => shape.kind === 'curve' && Array.isArray(shape.points))
    if (!curves.length) return null
    return curves.sort((a, b) => (b.points?.length ?? 0) - (a.points?.length ?? 0))[0]
      .points as number[][]
  } catch {
    return null
  }
}

describe('C6 simplifyPolyline 保真', () => {
  it('密集折线:抽稀后最大偏差不超过 epsilon,首尾保留', () => {
    const points = Array.from({ length: 6000 }, (_v, index) => {
      const x = (index / 5999) * (2 * Math.PI)
      return [x, Math.sin(x)]
    })
    const epsilon = (2 * Math.PI) * 0.0005
    const kept = simplifyPolyline(points, epsilon)
    expect(kept.length).toBeLessThan(points.length * 0.5)
    expect(kept[0]).toEqual(points[0])
    expect(kept[kept.length - 1]).toEqual(points[points.length - 1])
    // RDP 的构造性保证:所有原始点到简化折线的距离 ≤ epsilon
    expect(maxDeviation(points, kept)).toBeLessThanOrEqual(epsilon * 1.001)
  })

  it('真实图解曲线:今天的点数(≤3000)不会被改动(阈值是防御性的)', () => {
    const points = loadRealCurve()
    if (!points) return  // 没跑过第五轮评测时跳过
    expect(points.length).toBeGreaterThan(0)
    const epsilon = 1 * 0.0005
    if (points.length <= 3000) {
      // 返回同一个引用 = 一个点都没动
      expect(simplifyPolyline(points, epsilon)).toBe(points)
    }
  })

  it('阈值若降到 2000:真实曲线能省多少点、偏差多大(阈值定值依据)', () => {
    const points = loadRealCurve()
    if (!points) return
    if (points.length <= 2000) return
    const span = Math.max(
      Math.max(...points.map((p) => p[0])) - Math.min(...points.map((p) => p[0])),
      Math.max(...points.map((p) => p[1])) - Math.min(...points.map((p) => p[1])))
    const epsilon = span * 0.0005
    const kept = simplifyPolyline(points, epsilon, 2000)
    const deviation = maxDeviation(points, kept)
    // 记录量化结论:点显著变少,偏差仍 ≤ epsilon
    expect(kept.length).toBeLessThan(points.length)
    expect(deviation).toBeLessThanOrEqual(epsilon * 1.001)
    // 省点幅度达不到 30% 就说明这个阈值没意义(改用断言把结论钉住)
    expect(kept.length).toBeLessThanOrEqual(points.length * 0.7)
  })

  it('像素自适应:大画布保细节、小画布多抽,可见误差都 ≤0.4px', () => {
    const spanX = 2 * Math.PI
    const spanY = 2
    const diagonal = Math.hypot(spanX, spanY)
    // 2400 点(≈后端默认采样密度)用于核对"可见误差"这个像素级不变量
    const dense = Array.from({ length: 2400 }, (_v, index) => {
      const x = (index / 2399) * spanX
      return [x, Math.sin(20 * x)]
    })
    const budgetFor = (pxPerUnit: number) => ({
      pxPerUnit,
      ...pixelSimplifyBudget({
        pixelLength: diagonal * pxPerUnit,
        pxPerUnit,
        fallbackEpsilon: spanX * 0.0005,
      }),
    })
    const small = budgetFor(3.2)   // 320px 面板
    const big = budgetFor(16)      // 1600px 大画布
    const smallKept = simplifyPolyline(dense, small.epsilon, small.threshold)
    const bigKept = simplifyPolyline(dense, big.epsilon, big.threshold)
    // 1) 像素口径的可见误差:两者都必须 ≤ 0.45px(0.4px 容差 + 采样余量)
    expect(maxDeviation(dense, smallKept) * small.pxPerUnit).toBeLessThanOrEqual(0.45)
    expect(maxDeviation(dense, bigKept) * big.pxPerUnit).toBeLessThanOrEqual(0.45)
    // 2) 大画布更细(ε 更小)→ 绝不会比小画布抽得更狠
    expect(bigKept.length).toBeGreaterThanOrEqual(smallKept.length)

    // 3) 阈值门控:点数介于两个阈值之间时,小画布抽稀、大画布**原样保留**(细节不丢)
    const mid = Array.from({ length: 150 }, (_v, index) => {
      const x = (index / 149) * spanX
      return [x, Math.sin(6 * x)]
    })
    expect(mid.length).toBeGreaterThan(small.threshold)
    expect(mid.length).toBeLessThanOrEqual(big.threshold)
    expect(simplifyPolyline(mid, small.epsilon, small.threshold).length)
      .toBeLessThan(mid.length)
    // 返回同一引用 = 一个点都没动(这正是"大画布保细节"的直接证据)
    expect(simplifyPolyline(mid, big.epsilon, big.threshold)).toBe(mid)
  })
})

/** 折线抽稀:超过阈值才跑 Ramer–Douglas–Peucker,保首尾。 */

/** 每像素最多留几个点:一个点连半个像素都不到,留着也看不出来。 */
const POINTS_PER_PIXEL = 2
/** 允许的像素级偏差:RDP 容差按它换算回数据单位(0.4px 肉眼不可见)。 */
const PIXEL_EPSILON = 0.4
/** 阈值下限:再小的画布也不至于把一条 64 点的折线当"过密"。 */
const MIN_THRESHOLD = 64

export interface SimplifyBudget {
  /** 点数超过它才值得抽稀(按"这条线在画布上有多长"算)。 */
  threshold: number
  /** 数据单位的容差(由像素容差换算)。 */
  epsilon: number
}

/** 按画布像素决定抽稀预算。
 *
 * 固定阈值(1500 点)跟用户看到的东西无关:小画布上 1200 点早已远超像素密度,
 * 大画布上 4000 点可能刚好够却被削掉。这里两处都按像素算。
 * 布局未知(pxPerUnit/pixelLength ≤ 0,例如 SSR、首帧、测试)时**精确回退**旧行为。
 */
export function pixelSimplifyBudget(options: {
  /** 折线在画布上的像素长度(用视口对角线作上界,保证不会过度抽稀)。 */
  pixelLength: number
  /** 每个数据单位对应多少像素(两轴取平均)。 */
  pxPerUnit: number
  fallbackThreshold?: number
  fallbackEpsilon: number
}): SimplifyBudget {
  const fallback: SimplifyBudget = {
    threshold: options.fallbackThreshold ?? 1500,
    epsilon: options.fallbackEpsilon,
  }
  if (!(options.pxPerUnit > 0) || !(options.pixelLength > 0)) return fallback
  return {
    threshold: Math.max(
      MIN_THRESHOLD, Math.ceil(POINTS_PER_PIXEL * options.pixelLength),
    ),
    epsilon: PIXEL_EPSILON / options.pxPerUnit,
  }
}

/** 记录最近一次真正用上的预算(评测核验"像素自适应是否生效");不参与渲染逻辑。 */
let lastAppliedBudget: SimplifyBudget | null = null

export function recordSimplifyBudget(budget: SimplifyBudget): void {
  lastAppliedBudget = budget
}

export function lastSimplifyBudget(): SimplifyBudget | null {
  return lastAppliedBudget
}

function distanceToSegment(
  point: number[],
  start: number[],
  end: number[],
): number {
  const dx = end[0] - start[0]
  const dy = end[1] - start[1]
  if (dx === 0 && dy === 0) {
    return Math.hypot(point[0] - start[0], point[1] - start[1])
  }
  let t = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy)
    / (dx * dx + dy * dy)
  t = Math.max(0, Math.min(1, t))
  return Math.hypot(
    point[0] - (start[0] + t * dx),
    point[1] - (start[1] + t * dy),
  )
}

export function simplifyPolyline(
  points: number[][],
  epsilon: number,
  threshold = 3000,
): number[][] {
  if (!Array.isArray(points) || points.length <= Math.max(2, threshold)) {
    return points
  }
  if (!(epsilon > 0)) return points
  const count = points.length
  const keep = new Uint8Array(count)
  keep[0] = 1
  keep[count - 1] = 1
  const stack: Array<[number, number]> = [[0, count - 1]]
  while (stack.length) {
    const [start, end] = stack.pop() as [number, number]
    let farthest = -1
    let maxDistance = epsilon
    for (let index = start + 1; index < end; index += 1) {
      const distance = distanceToSegment(points[index], points[start], points[end])
      if (distance > maxDistance) {
        maxDistance = distance
        farthest = index
      }
    }
    if (farthest > 0) {
      keep[farthest] = 1
      stack.push([start, farthest], [farthest, end])
    }
  }
  return points.filter((_point, index) => keep[index] === 1)
}

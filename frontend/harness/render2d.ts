/** 图解评测用浏览器侧探针:真实 DiagramSvg 渲染 2D 图解,回读抽稀后的实际折线点数。
 *
 * 为什么必须在真浏览器里做:happy-dom 里没有布局尺寸,ε 会退化成 0、抽稀不触发;
 * 真浏览器有真实 640×420 容器,才能验证"渲染前抽稀"在真实链路里是否生效、是否保形。
 * 规格通过 window.__spec 注入,结果放在 window.__svgReport。
 */
import { createApp, h } from 'vue'
import DiagramSvg from '../src/components/diagram/DiagramSvg.vue'
import { lastSimplifyBudget } from '../src/utils/simplifyPolyline'
import type { DiagramSpec } from '../src/utils/diagramSpec'

declare global {
  interface Window {
    __spec?: DiagramSpec
    __svgReport?: Record<string, unknown>
    __buildSvgReport?: () => Record<string, unknown>
    /** 每次页面加载随机生成:评测工具据此判断"新页面已就绪",避免注入打到上一页。 */
    __harnessToken?: string
  }
}

// 先于任何 await 赋值,保证工具能立刻判定"这是新一次加载"。
window.__harnessToken = Math.random().toString(36).slice(2)

const host = document.getElementById('host') as HTMLDivElement

async function waitForSpec(): Promise<DiagramSpec> {
  for (let attempt = 0; attempt < 300; attempt += 1) {
    if (window.__spec) return window.__spec
    await new Promise((resolve) => setTimeout(resolve, 100))
  }
  throw new Error('timeout waiting for window.__spec')
}

function sourceCounts(spec: DiagramSpec): number[] {
  const counts: number[] = []
  for (const shape of spec.shapes ?? []) {
    const points = (shape as { points?: number[][] }).points
    if (Array.isArray(points) && points.length) counts.push(points.length)
  }
  return counts
}

window.__buildSvgReport = () => {
  const polylines = Array.from(host.querySelectorAll('polyline'))
  const drawn = polylines.map((node) => {
    const value = node.getAttribute('points') ?? ''
    return value.trim() ? value.trim().split(/\s+/).length : 0
  }).sort((a, b) => b - a)
  const svg = host.querySelector('svg')
  const box = svg ? (svg as unknown as { getBBox?: () => DOMRect }).getBBox?.() : null
  const report = {
    polylineCount: polylines.length,
    drawnCounts: drawn.slice(0, 6),
    sourceCounts: sourceCounts(window.__spec as DiagramSpec),
    viewBox: svg ? svg.getAttribute('viewBox') : null,
    svgBox: box ? { x: box.x, y: box.y, width: box.width, height: box.height } : null,
    // 组件真正用上的抽稀预算(像素自适应是否生效,以此为准而不是事后旁算)
    simplifyBudget: lastSimplifyBudget(),
  }
  window.__svgReport = report
  return report
}

waitForSpec().then((spec) => {
  createApp({ render: () => h(DiagramSvg, { spec }) }).mount(host)
  setTimeout(() => {
    window.__buildSvgReport?.()
  }, 400)
})

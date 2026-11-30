/** 图解评测用浏览器侧探针:把真实 Diagram3D 组件渲染到 canvas 并回读像素。
 *
 * 不是产品代码;由 backend/tools/browser_diagram_checks.py 通过 agent-browser 驱动。
 * 规格通过 window.__spec 注入,像素统计结果放在 window.__pixelStats。
 */
import { createApp, h } from 'vue'
import Diagram3D from '../src/components/diagram/Diagram3D.vue'
import type { DiagramSpec } from '../src/utils/diagramSpec'

declare global {
  interface Window {
    __spec?: DiagramSpec
    __renderReady?: boolean
    __pixelStats?: Record<string, unknown>
    __refreshStats?: (columns?: number, rows?: number) => Record<string, unknown>
  }
}

// WebGL 默认不保留绘制缓冲,toDataURL 会拿到空图;评测时强制保留。
const originalGetContext = HTMLCanvasElement.prototype.getContext
HTMLCanvasElement.prototype.getContext = function patched(
  this: HTMLCanvasElement, type: string, attrs?: unknown,
) {
  if (String(type).startsWith('webgl')) {
    attrs = { ...(attrs as Record<string, unknown> | undefined), preserveDrawingBuffer: true }
  }
  return (originalGetContext as unknown as (
    t: string, a?: unknown,
  ) => unknown).call(this, type, attrs)
} as unknown as typeof HTMLCanvasElement.prototype.getContext

const host = document.getElementById('host') as HTMLDivElement

async function waitForSpec(): Promise<DiagramSpec> {
  for (let attempt = 0; attempt < 300; attempt += 1) {
    if (window.__spec) return window.__spec
    await new Promise((resolve) => setTimeout(resolve, 100))
  }
  throw new Error('timeout waiting for window.__spec')
}

waitForSpec().then((spec) => {
  createApp({ render: () => h(Diagram3D, { spec }) }).mount(host)
})

function canvasOf(): HTMLCanvasElement | null {
  return host.querySelector('canvas')
}

/** 同步回读 WebGL 帧缓冲(preserveDrawingBuffer 已强制打开)。 */
function readFrame(): { width: number; height: number; data: Uint8ClampedArray } | null {
  const canvas = canvasOf()
  if (!canvas) return null
  const gl = (canvas.getContext('webgl2') || canvas.getContext('webgl')) as
    WebGLRenderingContext | null
  if (!gl) return null
  const width = canvas.width
  const height = canvas.height
  const buffer = new Uint8Array(width * height * 4)
  gl.readPixels(0, 0, width, height, gl.RGBA, gl.UNSIGNED_BYTE, buffer)
  return { width, height, data: new Uint8ClampedArray(buffer.buffer) }
}

function stats(): Record<string, unknown> {
  const frame = readFrame()
  const canvas = canvasOf()
  if (!frame || !canvas) return { error: 'no webgl canvas' }
  const { width, height, data } = frame
  let painted = 0
  const colors = new Map<string, number>()
  let minX = width
  let maxX = -1
  let minY = height
  let maxY = -1
  for (let y = 0; y < height; y += 1) {
    // readPixels 原点在左下,翻过来才是屏幕坐标
    const screenY = height - 1 - y
    for (let x = 0; x < width; x += 1) {
      const offset = (y * width + x) * 4
      if (data[offset + 3] <= 24) continue
      const key = `${data[offset] >> 4},${data[offset + 1] >> 4},${data[offset + 2] >> 4}`
      colors.set(key, (colors.get(key) || 0) + 1)
      painted += 1
      if (x < minX) minX = x
      if (x > maxX) maxX = x
      if (screenY < minY) minY = screenY
      if (screenY > maxY) maxY = screenY
    }
  }
  const rect = canvas.getBoundingClientRect()
  return {
    width,
    height,
    paintedRatio: painted / (width * height),
    distinctColors: colors.size,
    topColors: [...colors.entries()].sort((a, b) => b[1] - a[1]).slice(0, 3),
    boundingBox: painted ? { minX, maxX, minY, maxY } : null,
    rect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
  }
}

function silhouette(columns = 5, rows = 5): Record<string, number[]> {
  const frame = readFrame()
  if (!frame) return {}
  const { width, height, data } = frame
  const grid: number[][] = Array.from({ length: rows },
    () => Array.from({ length: columns }, () => 0))
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      if (data[(y * width + x) * 4 + 3] <= 24) continue
      const row = Math.min(rows - 1, Math.floor((height - 1 - y) / (height / rows)))
      const col = Math.min(columns - 1, Math.floor(x / (width / columns)))
      grid[row][col] += 1
    }
  }
  return Object.fromEntries(grid.map((row, index) => [`r${index}`, row]))
}

window.__pixelStats = {} as Record<string, unknown>

window.__refreshStats = (columns = 5, rows = 5) => {
  const value = { ...stats(), grid: silhouette(columns, rows) }
  window.__pixelStats = value
  return value
}


requestAnimationFrame(() => { window.__renderReady = true })

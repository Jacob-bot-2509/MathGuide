/** 图解评测用浏览器侧探针:走真实 GeoGebra 内核(离屏 Applet → getXML → DiagramSpec)。
 *
 * 不是产品代码;由 backend/tools/browser_diagram_checks.py 通过 agent-browser 驱动。
 * 用例通过 window.__cases 注入,结果放在 window.__ggbReport。
 */
import { convertGeoGebraCommands, geoGebraXmlFor } from '../src/services/geogebraKernel'
import { convertGeoGebra3DCommands } from '../src/services/geogebra3dKernel'

interface GgbCase {
  id: string
  commands: string[]
  title?: string
  mode?: '2d' | '3d'
  withXml?: boolean
}

interface GgbShape {
  kind?: string
  label?: string
  from?: unknown
  to?: unknown
  x?: unknown
  y?: unknown
  z?: unknown
  r?: unknown
  points?: number
}

interface GgbResult {
  id: string
  ok: boolean
  error?: string
  type?: string
  shapeKinds?: string[]
  shapeDetail?: GgbShape[]
  nodeCount?: number
  shapeCount?: number
  xml?: string
}

interface GgbReport {
  started: boolean
  done: boolean
  results: GgbResult[]
}

declare global {
  interface Window {
    __cases?: GgbCase[]
    __ggbReport?: GgbReport
  }
}

async function waitFor<T>(getter: () => T | undefined, timeoutMs = 30000): Promise<T> {
  const started = Date.now()
  for (;;) {
    const value = getter()
    if (value !== undefined) return value
    if (Date.now() - started > timeoutMs) throw new Error('timeout waiting for injected data')
    await new Promise((resolve) => setTimeout(resolve, 100))
  }
}

async function run(): Promise<void> {
  const cases = await waitFor(() => window.__cases)
  const report: GgbReport = { started: true, done: false, results: [] }
  window.__ggbReport = report
  const out = document.getElementById('out')
  for (const item of cases) {
    try {
      const convert = item.mode === '3d'
        ? convertGeoGebra3DCommands
        : convertGeoGebraCommands
      const spec = await convert(item.commands, item.title)
      const shapes = spec?.shapes || []
      const nodes = (spec as unknown as { nodes?: unknown[] })?.nodes || []
      const xml = item.withXml ? await geoGebraXmlFor(item.commands) : undefined
      report.results.push({
        id: item.id,
        ok: shapes.length > 0 || nodes.length > 0,
        type: spec?.type,
        shapeKinds: shapes.map((shape) => String(shape.kind)),
        shapeDetail: shapes.map((shape) => ({
          kind: String(shape.kind),
          label: shape.label === undefined ? undefined : String(shape.label),
          from: shape.from, to: shape.to,
          x: shape.x, y: shape.y, z: shape.z, r: shape.r,
          rx: shape.rx, ry: shape.ry, rotation: shape.rotation,
          height: shape.height, axis: shape.axis,
          points: Array.isArray(shape.points) ? shape.points.length : undefined,
        })),
        nodeCount: nodes.length,
        shapeCount: shapes.length,
        xml,
      })
    } catch (err) {
      report.results.push({
        id: item.id,
        ok: false,
        error: String((err as Error)?.message || err),
      })
    }
    if (out) out.textContent = JSON.stringify(report, null, 1)
  }
  report.done = true
  if (out) out.textContent = JSON.stringify(report, null, 1)
}

run()

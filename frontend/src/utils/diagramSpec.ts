/** 图解协议:后端只送结构化数据,前端只接受白名单字段与边界值。 */
import { shapeMesh } from '@/utils/meshBinary'

export type DiagramType =
  | 'tree'
  | 'relation'
  | 'flow'
  | 'geometry2d'
  | 'plot2d'
  | 'geometry3d'
  | 'surface3d'
  | 'geogebra2d'
  | 'geogebra3d'

export interface DiagramNode {
  id: string
  label: string
  kind?: string
  page?: number
}

export interface DiagramEdge {
  from: string
  to: string
  label?: string
  kind?: string
}

export interface DiagramShape {
  kind: string
  [key: string]: unknown
}

export interface DiagramAnnotation {
  x: number
  y: number
  z?: number
  text: string
}

export interface DiagramView {
  x: number
  y: number
  zoom: number
}

export interface DiagramSpec {
  schemaVersion?: number
  type: DiagramType
  title?: string
  nodes: DiagramNode[]
  edges: DiagramEdge[]
  shapes: DiagramShape[]
  annotations: DiagramAnnotation[]
  /** GeoGebra 引擎:模型生成的命令数组(已由后端白名单校验) */
  commands?: string[]
  view?: DiagramView
}

export interface DiagramBlock {
  id: string
  anchorIndex: number
  spec: DiagramSpec
}

export type MessageBlock =
  | { kind: 'text'; text: string }
  | { kind: 'diagram'; diagram: DiagramBlock }

const TYPES = new Set<DiagramType>([
  'tree', 'relation', 'flow', 'geometry2d', 'plot2d', 'geometry3d', 'surface3d',
  'geogebra2d', 'geogebra3d',
])
const MAX_NODES = 40
const MAX_EDGES = 80
const MAX_SHAPES = 100
const MAX_ANNOTATIONS = 40
// 保真 / 包体预算:改这里必须同步 backend/research_diagrams.py 顶部同名常量。
// 导出给单测/界面提示引用,避免"改常量就烂测试"。
export const MAX_POINTS = 12000   // 单形状点数(后端 _SHAPE_POINT_BUDGET)
const MAX_SEGMENTS = 6000
const MAX_SAMPLES = 6000             // 与 backend _CURVE_SAMPLES_MAX 对齐
const MAX_SURFACE_GRID = 101
const MAX_MATRIX_GRID = 41        // 矩阵是文字网格,列多了排不下:与曲面网格分开设上限
const MAX_DIAGRAMS = 2
export const MAX_TOTAL_POINTS = 30000  // 两张图合计(backend MAX_TOTAL_POINTS)
const GEO_MAX_COMMANDS = 30
const GEO_MAX_COMMAND_CHARS = 200
const GEO_FORBIDDEN = [
  'execute', 'javascript', 'setvalue', 'startanimation', 'play(',
  'delete', 'rename', 'setperspective', 'zoomin', 'zoomout', 'pan(',
  'image', 'text(', 'text[', 'http', '://', 'export', 'save', 'open(', 'load(',
  'script', 'setactiveview', 'setcoordsystem',
]

function sanitizeGeoCommands(raw: unknown): string[] | null {
  if (!Array.isArray(raw) || raw.length < 1 || raw.length > GEO_MAX_COMMANDS) return null
  const out: string[] = []
  for (const item of raw) {
    if (typeof item !== 'string') return null
    const command = item.trim()
    if (!command || command.length > GEO_MAX_COMMAND_CHARS) return null
    if (command.includes('\n') || command.includes('\r') || command.includes(';')) return null
    const lowered = command.toLowerCase()
    if (GEO_FORBIDDEN.some((token) => lowered.includes(token))) return null
    out.push(command)
  }
  return out
}
export const MAX_COORD = 1e6
const DIAGRAM_SCHEMA_VERSION = 1

function text(value: unknown, limit: number): string {
  return typeof value === 'string' ? value.trim().slice(0, limit) : ''
}

function number(value: unknown): number | null {
  const parsed = Number(value)
  if (!Number.isFinite(parsed) || parsed < -MAX_COORD || parsed > MAX_COORD) {
    return null
  }
  return parsed
}

function point(value: unknown): number[] | null {
  if (!Array.isArray(value) || value.length < 2 || value.length > 3) return null
  const parsed = value.map((item) => number(item))
  return parsed.every((item) => item !== null) ? parsed as number[] : null
}

const SHAPE_TEXT_KEYS = new Set([
  'label', 'expr', 'expr2', 'color', 'xexpr', 'yexpr', 'zexpr', 'fieldexpr',
])
const SHAPE_NUM_KEYS = [
  'x', 'y', 'z', 'r', 'radius', 'width', 'height', 'depth', 'rx', 'ry', 'rotation',
] as const

/** 超出预算时等步长抽稀并保首尾:直接截断会让曲线断在半路(结构错误的图)。 */
function thin<T>(items: T[], budget: number): T[] {
  if (items.length <= budget) return items
  if (budget < 2) return items.slice(0, budget)
  const stride = Math.ceil(items.length / budget)
  const kept: T[] = []
  for (let i = 0; i < items.length; i += stride) kept.push(items[i])
  const last = items[items.length - 1]
  if (kept[kept.length - 1] !== last) kept.push(last)
  return kept
}

function sanitizeShape(raw: unknown): DiagramShape | null {
  if (!raw || typeof raw !== 'object') return null
  const item = raw as Record<string, unknown>
  const kind = text(item.kind, 40)
  if (!kind) return null
  const out: DiagramShape = { kind }
  for (const key of SHAPE_NUM_KEYS) {
    if (!(key in item)) continue
    const parsed = number(item[key])
    if (parsed !== null) out[key] = parsed
  }
  if (out.kind === 'circle' && !(Number(out.r) > 1e-9) && !(Number(out.radius) > 1e-9)) {
    // 后端已按 rx/ry 补齐;这里是兜底,避免模型只给 rx/ry 时圆被画成默认半径。
    const rx = Number(out.rx)
    const ry = Number(out.ry)
    const fallback = Math.max(rx > 0 ? rx : 0, ry > 0 ? ry : 0)
    if (fallback > 1e-9) out.r = fallback
  }
  for (const key of SHAPE_TEXT_KEYS) {
    if (!(key in item)) continue
    const cleaned = text(item[key], 200)
    if (key === 'label' && cleaned.toLowerCase() === 'djj') continue
    if (cleaned) out[key] = cleaned
  }
  for (const key of ['rows', 'cols', 'samples'] as const) {
    if (!(key in item)) continue
    const parsed = number(item[key])
    if (parsed !== null && Number.isInteger(parsed)) {
      const cap = key === 'samples'
        ? MAX_SAMPLES
        : (kind === 'matrix' ? MAX_MATRIX_GRID : MAX_SURFACE_GRID)
      out[key] = Math.max(2, Math.min(cap, parsed))
    }
  }
  if ('resolution' in item) {
    const parsed = number(item.resolution)
    if (parsed !== null && Number.isInteger(parsed)) {
      // 与后端 _shape 的写法一致(8..240):2D 隐式曲线采样上限就是 240,
      // 3D 网格在采样端按顶点预算收敛。以前这里夹到 76,规格里的分辨率与实际采样不符。
      out.resolution = Math.max(8, Math.min(240, parsed))
    }
  }
  if ('domain' in item && Array.isArray(item.domain)
    && (item.domain.length === 2 || item.domain.length === 4 || item.domain.length === 6)) {
    const parsed = item.domain.map((n) => number(n))
    if (parsed.every((n) => n !== null)) out.domain = parsed
  }
  if ('points' in item && Array.isArray(item.points)) {
    // 超预算抽稀(保首尾)而不是截断:后端已按同一预算对齐,这里只是兜底。
    const pts = thin(item.points, MAX_POINTS)
      .map(point)
      .filter((p): p is number[] => p !== null)
    if (pts.length) out.points = pts
  }
  if ('segments' in item && Array.isArray(item.segments)) {
    // 多段曲线(间断/渐近线/隐式等值线):每段至少 2 点,总点数与 points 共用预算。
    // 段数超限也抽稀——直接丢整段会"少画一块图"。
    const keptSegs = thin(item.segments, MAX_SEGMENTS)
    const perSeg = Math.max(2, Math.floor(MAX_POINTS / Math.max(1, keptSegs.length)))
    const segments: number[][][] = []
    let budget = 0
    for (const seg of keptSegs) {
      if (!Array.isArray(seg) || budget >= MAX_POINTS) continue
      const pts = thin(seg, Math.min(perSeg, MAX_POINTS - budget))
        .map(point)
        .filter((p): p is number[] => p !== null)
      if (pts.length >= 2) {
        segments.push(pts)
        budget += pts.length
      }
    }
    if (segments.length) out.segments = segments
  }
  for (const key of ['positions_b64', 'indices_b64'] as const) {
    const value = item[key]
    if (typeof value === 'string' && value.length > 0 && value.length <= 12_000_000) {
      out[key] = value.trim()
    }
  }
  for (const key of ['vertexCount', 'indexCount'] as const) {
    if (!(key in item)) continue
    const parsed = Number(item[key])
    if (Number.isInteger(parsed) && parsed >= 0 && parsed <= 600_000) {
      out[key] = parsed
    }
  }
  if (typeof item.encoding === 'string' && item.encoding) {
    const cleaned = text(item.encoding, 40)
    if (cleaned) out.encoding = cleaned
  }
  if (item.indexType === 'u16' || item.indexType === 'u32') {
    out.indexType = item.indexType
  }
  if ('positions' in item && Array.isArray(item.positions)) {
    const usable = Math.floor(Math.min(item.positions.length, 300_000) / 3) * 3
    if (usable >= 9) {
      const cleaned = item.positions.slice(0, usable).map((n) => number(n))
      if (cleaned.every((n): n is number => n !== null)) {
        out.positions = cleaned
      }
    }
  }
  if ('indices' in item && Array.isArray(item.indices) && Array.isArray(out.positions)) {
    const maxVertex = out.positions.length / 3
    const usable = Math.floor(Math.min(item.indices.length, 600_000) / 3) * 3
    const cleaned: number[] = []
    for (let i = 0; i < usable; i += 3) {
      const a = Number(item.indices[i])
      const b = Number(item.indices[i + 1])
      const c = Number(item.indices[i + 2])
      if (Number.isInteger(a) && Number.isInteger(b) && Number.isInteger(c)
        && a >= 0 && a < maxVertex && b >= 0 && b < maxVertex && c >= 0 && c < maxVertex) {
        cleaned.push(a, b, c)
      }
    }
    if (cleaned.length >= 3) out.indices = cleaned
  }
  for (const key of ['from', 'to', 'normal', 'axis']) {
    if (key in item) {
      const parsed = point(item[key])
      if (parsed) out[key] = parsed
    }
  }
  if (['segment', 'line', 'vector', 'axis'].includes(kind)
    && (!Array.isArray(out.from) || !Array.isArray(out.to))) {
    return null
  }
  if (kind === 'point' && (typeof out.x !== 'number' || typeof out.y !== 'number')) {
    return null
  }
  if ((kind === 'surface' || kind === 'parametric_surface' || kind === 'polygon')
    && !Array.isArray(out.points)) {
    return null
  }
  if (kind === 'implicit_surface' && !shapeMesh(out)) {
    return null
  }
  return out
}

function renderableShape(shape: DiagramShape, type?: DiagramType): boolean {
  const spatial = type === 'geometry3d' || type === 'surface3d'
  if (shape.kind === 'axis') return false
  if (['curve', 'polygon', 'surface', 'parametric_surface', 'parametric_curve'].includes(shape.kind)) {
    return Array.isArray(shape.points) && shape.points.length > 0
  }
  if (shape.kind === 'implicit_curve' || shape.kind === 'implicit_curve3d') {
    return (Array.isArray(shape.segments) && shape.segments.length > 0)
      || (Array.isArray(shape.points) && shape.points.length > 0)
  }
  if (shape.kind === 'implicit_surface') {
    return shapeMesh(shape) !== null
  }
  if (shape.kind === 'ellipse') {
    if (typeof shape.x !== 'number' || typeof shape.y !== 'number'
      || !(Number(shape.rx) > 1e-9) || !(Number(shape.ry) > 1e-9)) {
      return false
    }
    return !spatial || typeof shape.z === 'number'
  }
  if (shape.kind === 'point' || shape.kind === 'circle') {
    if (spatial && shape.kind === 'circle') {
      return typeof shape.x === 'number' && typeof shape.y === 'number'
        && typeof shape.z === 'number'
    }
    return typeof shape.x === 'number' && typeof shape.y === 'number'
  }
  if (shape.kind === 'plane') {
    return !spatial || (
      typeof shape.x === 'number' && typeof shape.y === 'number'
      && typeof shape.z === 'number'
    )
  }
  if (['segment', 'line', 'vector'].includes(shape.kind)) {
    return Array.isArray(shape.from) && Array.isArray(shape.to)
  }
  return true
}

export function parseDiagramSpec(raw: unknown): DiagramSpec | null {
  if (!raw || typeof raw !== 'object') return null
  const item = raw as Record<string, unknown>
  const type = text(item.type, 40) as DiagramType
  if (!TYPES.has(type)) return null
  const version = Number(item.schemaVersion)
  if (Number.isFinite(version) && version > DIAGRAM_SCHEMA_VERSION) return null

  if (type === 'geogebra2d' || type === 'geogebra3d') {
    const commands = sanitizeGeoCommands(item.commands)
    if (!commands) return null
    const spec: DiagramSpec = {
      schemaVersion: DIAGRAM_SCHEMA_VERSION,
      type, nodes: [], edges: [], shapes: [], annotations: [], commands,
    }
    const geoTitle = text(item.title, 200)
    if (geoTitle) spec.title = geoTitle
    return spec
  }

  const nodes: DiagramNode[] = []
  const nodeIds = new Set<string>()
  if (Array.isArray(item.nodes)) {
    for (const entry of item.nodes.slice(0, MAX_NODES + 1)) {
      if (!entry || typeof entry !== 'object') continue
      const node = entry as Record<string, unknown>
      const id = text(node.id, 64)
      const label = text(node.label, 200)
      if (!id || !label || nodeIds.has(id)) continue
      nodeIds.add(id)
      const out: DiagramNode = { id, label }
      const kind = text(node.kind, 40)
      if (kind) out.kind = kind
      const page = Number(node.page)
      if (Number.isInteger(page) && page > 0) out.page = page
      nodes.push(out)
    }
    if (nodes.length > MAX_NODES) return null
  }

  const edges: DiagramEdge[] = []
  if (Array.isArray(item.edges)) {
    for (const entry of item.edges.slice(0, MAX_EDGES + 1)) {
      if (!entry || typeof entry !== 'object') continue
      const edge = entry as Record<string, unknown>
      const from = text(edge.from, 64)
      const to = text(edge.to, 64)
      if (!from || !to) continue
      if (nodeIds.size && (!nodeIds.has(from) || !nodeIds.has(to))) continue
      const out: DiagramEdge = { from, to }
      const label = text(edge.label, 200)
      if (label) out.label = label
      const kind = text(edge.kind, 40)
      if (kind) out.kind = kind
      edges.push(out)
    }
    if (edges.length > MAX_EDGES) return null
  }

  const shapes: DiagramShape[] = []
  if (Array.isArray(item.shapes)) {
    for (const entry of item.shapes.slice(0, MAX_SHAPES + 1)) {
      const shape = sanitizeShape(entry)
      if (shape) shapes.push(shape)
    }
    if (shapes.length > MAX_SHAPES) return null
  }

  const annotations: DiagramAnnotation[] = []
  if (Array.isArray(item.annotations)) {
    for (const entry of item.annotations.slice(0, MAX_ANNOTATIONS + 1)) {
      if (!entry || typeof entry !== 'object') continue
      const note = entry as Record<string, unknown>
      const x = number(note.x)
      const y = number(note.y)
      const body = text(note.text, 400)
      if (x === null || y === null || !body) continue
      const out: DiagramAnnotation = { x, y, text: body }
      const z = number(note.z)
      if (z !== null) out.z = z
      annotations.push(out)
    }
    if (annotations.length > MAX_ANNOTATIONS) return null
  }

  if (!nodes.length && !shapes.length && !annotations.length) return null
  // 类型与结构必须自洽,避免把关系图数据塞进三维画布渲染成空白。
  if (type === 'tree' || type === 'relation' || type === 'flow') {
    if (!nodes.length) return null
  } else if (!shapes.length || !shapes.some((s) => renderableShape(s, type))) {
    return null
  }
  if (type === 'surface3d' && !shapes.some((s) => (
    s.kind === 'surface' || s.kind === 'parametric_surface' || s.kind === 'implicit_surface'
  ))) {
    return null
  }

  const spec: DiagramSpec = {
    schemaVersion: DIAGRAM_SCHEMA_VERSION,
    type, nodes, edges, shapes, annotations,
  }
  const title = text(item.title, 200)
  if (title) spec.title = title
  if (item.view && typeof item.view === 'object') {
    const view = item.view as Record<string, unknown>
    const x = number(view.x)
    const y = number(view.y)
    const zoom = number(view.zoom)
    if (x !== null && y !== null && zoom !== null && zoom > 0) {
      spec.view = { x, y, zoom: Math.min(8, Math.max(0.1, zoom)) }
    }
  }
  return spec
}

export function parseDiagramEvent(payload: unknown): DiagramBlock | null {
  if (!payload || typeof payload !== 'object') return null
  const frame = payload as Record<string, unknown>
  if (frame.mg_event !== 'diagram') return null
  const id = text(frame.anchorId, 80)
  const anchor = Number(frame.anchorIndex)
  const spec = parseDiagramSpec(frame.diagram)
  if (!id || !spec || !Number.isInteger(anchor) || anchor < 0) return null
  return { id, anchorIndex: anchor, spec }
}

// 图与正文的方位词校正:模型常写“如下图”,但图实际排在句子之前(或相反)。
// 只改紧邻图的那一段前后 200 字,避免误伤远处的“下图”。
const BELOW_TO_ABOVE: Array<[RegExp, string]> = [
  [/如下图/g, '如上图'],
  [/下图所示/g, '上图所示'],
  [/如下图/g, '如上图'],
  [/下图/g, '上图'],
  [/下面的图/g, '上面的图'],
  [/below/gi, 'above'],
]
const ABOVE_TO_BELOW: Array<[RegExp, string]> = [
  [/如上图所示/g, '如下图所示'],
  [/如上图/g, '如下图'],
  [/上图所示/g, '下图所示'],
  [/上图/g, '下图'],
  [/上面的图/g, '下面的图'],
  [/above/gi, 'below'],
]

function normalizeDirection(text: string, figureAbove: boolean): string {
  let out = text
  for (const [re, to] of (figureAbove ? BELOW_TO_ABOVE : ABOVE_TO_BELOW)) {
    out = out.replace(re, to)
  }
  return out
}

export function splitMessageBlocks(
  content: string,
  diagrams: DiagramBlock[] | undefined,
): MessageBlock[] {
  const blocks: MessageBlock[] = []
  const sorted = [...(diagrams || [])]
    .filter((item) => item && item.spec)
    .sort((a, b) => a.anchorIndex - b.anchorIndex)
  let cursor = 0
  for (const diagram of sorted) {
    const at = Math.max(cursor, Math.min(content.length, Math.trunc(diagram.anchorIndex)))
    if (at > cursor) {
      blocks.push({ kind: 'text', text: content.slice(cursor, at) })
      cursor = at
    }
    blocks.push({ kind: 'diagram', diagram })
  }
  if (cursor < content.length) {
    blocks.push({ kind: 'text', text: content.slice(cursor) })
  }
  if (!blocks.length) blocks.push({ kind: 'text', text: content })
  for (let i = 0; i < blocks.length; i++) {
    const block = blocks[i]
    if (block.kind !== 'text') continue
    const prevDiagram = i > 0 && blocks[i - 1].kind === 'diagram'
    const nextDiagram = i + 1 < blocks.length && blocks[i + 1].kind === 'diagram'
    if (prevDiagram) {
      block.text = normalizeDirection(block.text.slice(0, 200), true)
        + block.text.slice(200)
    } else if (nextDiagram) {
      const start = Math.max(0, block.text.length - 200)
      block.text = block.text.slice(0, start)
        + normalizeDirection(block.text.slice(start), false)
    }
  }
  return blocks
}

function specPoints(spec: DiagramSpec): number {
  return spec.shapes.reduce((sum, shape) => (
    sum + (Array.isArray(shape.points) ? shape.points.length : 0)
  ), 0)
}

export function appendDiagram(
  existing: DiagramBlock[] | undefined,
  incoming: DiagramBlock,
): DiagramBlock[] {
  const current = existing || []
  if (current.some((item) => item.id === incoming.id)) return current
  if (current.length >= MAX_DIAGRAMS) return current
  const points = current.reduce((sum, item) => sum + specPoints(item.spec), 0)
  if (points + specPoints(incoming.spec) > MAX_TOTAL_POINTS) return current
  return [...current, incoming]
}

/** 树/关系图折叠:隐藏被折叠节点的全部后代,保留节点本身。 */
export function filterCollapsed(
  spec: DiagramSpec,
  collapsed: Set<string>,
): DiagramSpec {
  if (!collapsed.size || (spec.type !== 'tree' && spec.type !== 'relation')) {
    return spec
  }
  const children = new Map<string, string[]>()
  for (const node of spec.nodes) children.set(node.id, [])
  for (const edge of spec.edges) {
    children.get(edge.from)?.push(edge.to)
  }
  const hidden = new Set<string>()
  const hide = (id: string, visited: Set<string>): void => {
    for (const child of children.get(id) || []) {
      if (visited.has(child)) continue
      visited.add(child)
      hidden.add(child)
      hide(child, visited)
    }
  }
  for (const id of collapsed) hide(id, new Set([id]))
  return {
    ...spec,
    nodes: spec.nodes.filter((node) => !hidden.has(node.id)),
    edges: spec.edges.filter((edge) => !hidden.has(edge.from) && !hidden.has(edge.to)),
  }
}

export interface PaperOutlineLike {
  title: string
  children?: PaperOutlineLike[]
  pageStart?: number
}

export interface PaperStructureLike {
  question: string
  methods: string[]
  conclusions: string[]
  limitations: string[]
  outline: PaperOutlineLike[]
}

/** 论文脑图只读缓存结构,不调用模型。 */
export function buildPaperDiagram(
  structure: PaperStructureLike,
  title = '论文',
): DiagramSpec {
  const nodes: DiagramNode[] = []
  const edges: DiagramEdge[] = []
  let nextId = 0
  const add = (label: string, kind: string, page?: number): string | null => {
    if (nodes.length >= MAX_NODES) return null
    const clean = label.trim().slice(0, 200)
    if (!clean) return null
    const id = `p${nextId++}`
    const node: DiagramNode = { id, label: clean, kind }
    if (page && page > 0) node.page = page
    nodes.push(node)
    return id
  }
  const link = (from: string | null, to: string | null): void => {
    if (from && to && edges.length < MAX_EDGES) edges.push({ from, to })
  }

  const root = add(title, 'root')!
  const question = structure.question.trim()
  if (question) {
    const section = add('研究问题', 'section')
    link(root, section)
    link(section, add(question, 'item'))
  }
  const groups: Array<[string, string[]]> = [
    ['方法', structure.methods],
    ['结论', structure.conclusions],
    ['局限', structure.limitations],
  ]
  for (const [label, items] of groups) {
    if (!items.length) continue
    const section = add(label, 'section')
    link(root, section)
    for (const item of items.slice(0, 6)) link(section, add(item, 'item'))
  }
  if (structure.outline.length) {
    const section = add('章节', 'section')
    link(root, section)
    const walk = (items: PaperOutlineLike[], parent: string | null, depth: number): void => {
      if (depth > 4) return
      for (const item of items) {
        const id = add(item.title, 'outline', item.pageStart)
        link(parent, id)
        if (id && item.children?.length) walk(item.children, id, depth + 1)
      }
    }
    walk(structure.outline, section, 0)
  }
  return { type: 'tree', nodes, edges, shapes: [], annotations: [] }
}

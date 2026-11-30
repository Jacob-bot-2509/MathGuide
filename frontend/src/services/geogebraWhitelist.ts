/** 前端 GeoGebra 命令兜底校验 + 命令名归一化。
 *
 * 后端 `validate_geogebra()` 已经做递归白名单/禁用词/自引用检查与命令名归一化;
 * 这里再挡一层,防止旧缓存、多端复用或后端被绕过时把任意命令直接送进 Applet。
 *
 * 与后端一致的两条约定(见 backend/research_diagrams.py 的 _GEO_CANONICAL/_GEO_ALIASES):
 *   1. 输入宽松:小写、简写都接受,这里改写成**官方命令名与官方大小写**;
 *   2. 输出严格:改写后仍不在白名单里的命令才丢弃——不再"静默少画一块"。
 * 命令名两头若漂移,backend/tests/test_geogebra_whitelist_parity.py 会直接失败。
 */

export type GeoGebraMode = '2d' | '3d'

const COMMANDS_2D = new Set([
  'Point', 'Segment', 'Line', 'Ray', 'Vector', 'Circle', 'Ellipse',
  'Polygon', 'Curve', 'Function', 'Tangent', 'Intersect', 'Derivative',
  'Integral', 'Root', 'Extremum', 'Solve', 'NSolve', 'Angle', 'Distance',
  'Midpoint', 'Normal', 'PerpendicularLine', 'PerpendicularBisector',
  'PerpendicularVector', 'ParallelLine',
])

const COMMANDS_3D = new Set([
  ...COMMANDS_2D,
  'Surface', 'Plane', 'Sphere', 'Cube', 'Cylinder', 'Cone', 'Prism',
  'Pyramid', 'Tetrahedron', 'Octahedron', 'Icosahedron', 'Dodecahedron',
])

// 数学函数不是 GeoGebra 命令,但允许出现在表达式里。
const MATH_FUNCTIONS = new Set([
  'sin', 'cos', 'tan', 'cot', 'sec', 'csc', 'asin', 'acos', 'atan',
  'sinh', 'cosh', 'tanh', 'sqrt', 'abs', 'exp', 'log', 'ln', 'floor',
  'ceil', 'round', 'min', 'max', 'mod', 'if', 'nroot', 'cbrt', 'real',
  'imag', 'arg',
])

const FORBIDDEN = [
  'execute', 'javascript', 'setvalue', 'startanimation', 'play(',
  'delete', 'rename', 'setperspective', 'zoomin', 'zoomout', 'pan(',
  'image', 'text(', 'text[', 'http', '://', 'export', 'save', 'open(', 'load(',
  'script', 'setactiveview', 'setcoordsystem',
]

const MAX_COMMAND_CHARS = 200
const DEF_RE = /^([A-Za-z]\w*)\s*(?:\([^)]*\))?\s*(?::=|:|=)\s*(\S.*)$/s
const FUNC_DEF_RE = /^([A-Za-z]\w*\s*\([^)]*\)\s*=\s*)(.*)$/s
const CALL_RE = /[A-Za-z_]\w*(?=\s*[(\[])/g

// 简写 → 真实命令名(GeoGebra 里不存在 Perpendicular/Parallel/ParallelLine)。
const ALIASES: Record<string, string> = {
  perpendicular: 'PerpendicularLine',
  perpendicularline: 'PerpendicularLine',
  perpendicularbisector: 'PerpendicularBisector',
  parallel: 'Line',
  parallelline: 'Line',
}

// 大小写归一:evalCommand 区分大小写(midpoint 无效、Midpoint 有效)。
const CANONICAL: Record<string, string> = {
  point: 'Point', segment: 'Segment', line: 'Line', ray: 'Ray',
  vector: 'Vector', circle: 'Circle', ellipse: 'Ellipse', polygon: 'Polygon',
  curve: 'Curve', function: 'Function', tangent: 'Tangent',
  intersect: 'Intersect', intersection: 'Intersect', derivative: 'Derivative',
  integral: 'Integral', root: 'Root', extremum: 'Extremum', solve: 'Solve',
  nsolve: 'NSolve', angle: 'Angle', distance: 'Distance', midpoint: 'Midpoint',
  normal: 'Normal', surface: 'Surface', plane: 'Plane', sphere: 'Sphere',
  cube: 'Cube', cylinder: 'Cylinder', cone: 'Cone', prism: 'Prism',
  pyramid: 'Pyramid', tetrahedron: 'Tetrahedron', octahedron: 'Octahedron',
  icosahedron: 'Icosahedron', dodecahedron: 'Dodecahedron',
  perpendicularvector: 'PerpendicularVector',
}

/** 只改「命令位置」上的名字:函数定义头 f(x)= 与自定义标签一律不动。 */
function normalizeCommand(command: string): string {
  const definition = FUNC_DEF_RE.exec(command)
  const head = definition ? definition[1] : ''
  let body = definition ? definition[2] : command
  body = body.replace(CALL_RE, (name) => CANONICAL[name.toLowerCase()] ?? name)
  for (const [alias, real] of Object.entries(ALIASES)) {
    body = body.replace(
      new RegExp(`(?<![A-Za-z0-9_])${alias}(?=\\s*[\\[(])`, 'gi'), real)
  }
  return head + body
}

function callNames(command: string): string[] {
  const definition = FUNC_DEF_RE.exec(command)
  const body = definition ? definition[2] : command
  return Array.from(body.matchAll(CALL_RE), (match) => match[0])
}

/** 返回可安全下发的命令子集;全部不合法时返回空数组。 */
export function sanitizeGeoGebraCommands(
  commands: string[],
  mode: GeoGebraMode = '2d',
): string[] {
  const allowed = mode === '3d' ? COMMANDS_3D : COMMANDS_2D
  const defined = new Set<string>()
  const kept: string[] = []
  for (const item of commands) {
    if (typeof item !== 'string') continue
    const command = item.trim()
    if (!command || command.length > MAX_COMMAND_CHARS) continue
    if (/[\r\n;]/.test(command)) continue
    const lowered = command.toLowerCase()
    if (FORBIDDEN.some((token) => lowered.includes(token))) continue
    // 先归一化(小写/简写 → 官方命令名),再按白名单校验:能改好的不丢。
    const normalized = normalizeCommand(command)
    const names = callNames(normalized)
    if (!names.every((name) => (
      allowed.has(name)
      || MATH_FUNCTIONS.has(name.toLowerCase())
      || defined.has(name)
    ))) {
      continue
    }
    kept.push(normalized)
    const definition = DEF_RE.exec(normalized)
    if (definition && FUNC_DEF_RE.test(normalized)) defined.add(definition[1])
  }
  return kept
}

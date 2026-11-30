/** 隐式曲面网格解码:后端编码为 Float32 positions + Uint32 indices + base64。 */

export interface DecodedMesh {
  positions: Float32Array
  indices: Uint16Array | Uint32Array
}

const cache = new WeakMap<object, DecodedMesh | null>()

// 与 backend _MAX_COORD / diagramSpec MAX_COORD 对齐;旧值 1e4 会把大尺度网格整块丢掉。
const MAX_MESH_COORD = 1e6
const MAX_MESH_FLOATS = 300_000
const MAX_MESH_INDICES = 600_000

function decodeBase64(value: string): Uint8Array | null {
  try {
    const binary = atob(value)
    const bytes = new Uint8Array(binary.length)
    for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i)
    return bytes
  } catch {
    return null
  }
}

function validDecodedMesh(
  positions: Float32Array,
  indices: Uint16Array | Uint32Array,
): boolean {
  if (positions.length < 9 || positions.length > MAX_MESH_FLOATS
    || positions.length % 3 !== 0) {
    return false
  }
  if (indices.length < 3 || indices.length > MAX_MESH_INDICES
    || indices.length % 3 !== 0) {
    return false
  }
  for (let i = 0; i < positions.length; i += 1) {
    const v = positions[i]
    if (!Number.isFinite(v) || v < -MAX_MESH_COORD || v > MAX_MESH_COORD) {
      return false
    }
  }
  const vertexCount = positions.length / 3
  for (let i = 0; i < indices.length; i += 1) {
    if (indices[i] >= vertexCount) return false
  }
  return true
}


/** 从 DiagramShape 解出网格;兼容旧的 positions/indices JSON,并校验顶点与下标越界。 */
export function shapeMesh(shape: Record<string, unknown>): DecodedMesh | null {
  const cached = cache.get(shape)
  if (cached !== undefined) return cached
  let result: DecodedMesh | null = null
  const posB64 = typeof shape.positions_b64 === 'string' ? shape.positions_b64 : ''
  const idxB64 = typeof shape.indices_b64 === 'string' ? shape.indices_b64 : ''
  if (posB64 && idxB64) {
    const posBytes = decodeBase64(posB64)
    const idxBytes = decodeBase64(idxB64)
    const indexWidth = shape.indexType === 'u16' ? 2 : 4
    if (posBytes && idxBytes && posBytes.length % 4 === 0
      && idxBytes.length % indexWidth === 0) {
      const positions = new Float32Array(
        posBytes.buffer, posBytes.byteOffset, posBytes.length / 4,
      )
      const indexType = shape.indexType === 'u16' ? 'u16' : 'u32'
      const indices = indexType === 'u16'
        ? new Uint16Array(idxBytes.buffer, idxBytes.byteOffset, idxBytes.length / 2)
        : new Uint32Array(idxBytes.buffer, idxBytes.byteOffset, idxBytes.length / 4)
      if (validDecodedMesh(positions, indices)) {
        result = { positions, indices }
      }
    }
  } else if (Array.isArray(shape.positions) && Array.isArray(shape.indices)
    && shape.positions.length >= 9 && shape.indices.length >= 3) {
    const rawPos = shape.positions
    const rawIdx = shape.indices
    if (rawPos.length % 3 === 0 && rawPos.length <= MAX_MESH_FLOATS
      && rawIdx.length % 3 === 0 && rawIdx.length <= MAX_MESH_INDICES) {
      let ok = true
      const positions = new Float32Array(rawPos.length)
      for (let i = 0; i < rawPos.length; i += 1) {
        const v = Number(rawPos[i])
        if (!Number.isFinite(v) || v < -MAX_MESH_COORD || v > MAX_MESH_COORD) {
          ok = false
          break
        }
        positions[i] = v
      }
      const vertexCount = positions.length / 3
      const indices = new Uint32Array(rawIdx.length)
      if (ok) {
        for (let i = 0; i < rawIdx.length; i += 1) {
          const v = Number(rawIdx[i])
          if (!Number.isFinite(v) || v < 0 || Math.trunc(v) >= vertexCount) {
            ok = false
            break
          }
          indices[i] = Math.trunc(v)
        }
      }
      if (ok && validDecodedMesh(positions, indices)) {
        result = { positions, indices }
      }
    }
  }
  cache.set(shape, result)
  return result
}

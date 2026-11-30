import { describe, expect, it } from 'vitest'

import { sanitizeGeoGebraCommands } from './geogebraWhitelist'

describe('sanitizeGeoGebraCommands', () => {
  it('保留官方命令与嵌套的官方命令', () => {
    const commands = [
      'A=(0,0)', 'B=(1,1)', 'l=Line(A,B)',
      'i=Intersect(PerpendicularBisector(A,B),l)',
    ]
    expect(sanitizeGeoGebraCommands(commands)).toEqual(commands)
  })

  it('丢弃禁用词与分号;别名/小写改写成官方写法(不再静默丢命令)', () => {
    const kept = sanitizeGeoGebraCommands([
      'A=(0,0)',
      'Execute("x")',
      'B=(1,1);C=(2,2)',
      'p=Perpendicular(A,l)',
      'M=midpoint(A,B)',
      'i=Intersect(UnknownCmd(A),l)',
    ])
    expect(kept).toEqual([
      'A=(0,0)',
      'p=PerpendicularLine(A,l)',   // 简写 → 真实命令名
      'M=Midpoint(A,B)',            // 小写 → 官方大小写
    ])
  })

  it('parallel 系列改写成真正存在的命令名 Line', () => {
    expect(sanitizeGeoGebraCommands(['q=Parallel(A,l)']))
      .toEqual(['q=Line(A,l)'])
    expect(sanitizeGeoGebraCommands(['q=ParallelLine(A,l)']))
      .toEqual(['q=Line(A,l)'])
  })

  it('实测不存在的 ParallelVector 被拒,PerpendicularVector 放行且小写会归一', () => {
    // Applet 对 ParallelVector(Line) 不产出任何几何(实测 XML 里没有 vector 元素)
    expect(sanitizeGeoGebraCommands(['l:y=2x', 'v=ParallelVector(l)']))
      .toEqual(['l:y=2x'])
    expect(sanitizeGeoGebraCommands(['l:y=2x', 'v=perpendicularvector(l)']))
      .toEqual(['l:y=2x', 'v=PerpendicularVector(l)'])
  })

  it('函数定义头与自定义标签不被改写', () => {
    expect(sanitizeGeoGebraCommands(['f(x)=x^2', 'g(t)=f(t)+1']))
      .toEqual(['f(x)=x^2', 'g(t)=f(t)+1'])
  })

  it('允许数学函数和已定义的自定义函数', () => {
    const kept = sanitizeGeoGebraCommands([
      'f(x)=sin(x)+x^2',
      'g(x)=f(x)+1',
      'A=(1,f(2))',
    ])
    expect(kept).toEqual([
      'f(x)=sin(x)+x^2',
      'g(x)=f(x)+1',
      'A=(1,f(2))',
    ])
  })

  it('3D 命令只在 3d 模式放行', () => {
    expect(sanitizeGeoGebraCommands(['s=Sphere((0,0,0),2)'])).toEqual([])
    expect(sanitizeGeoGebraCommands(['s=Sphere((0,0,0),2)'], '3d'))
      .toEqual(['s=Sphere((0,0,0),2)'])
  })
})

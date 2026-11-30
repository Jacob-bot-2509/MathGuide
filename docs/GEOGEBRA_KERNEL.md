# GeoGebra 2D 隐藏内核

日期：2026-11-03
关联：[图解不变量](DIAGRAM_INVARIANTS.md) · [表示形式契约](REPRESENTATION_CONTRACT.md)

目标：用 GeoGebra 的构造/求交/切线能力保证数学正确，但页面仍由 MathGuide 自己的 SVG 渲染。

## 分工

```
模型 → GeoGebra 命令（后端白名单校验）
     → 离屏 GeoGebra Applet 执行
     → getXML() 读取构造结果
     → geogebraSpec.ts 转成 DiagramSpec
     → DiagramSvg 绘制
```

GeoGebra 画布不显示。隐藏 Applet 固定在屏幕外，页面只出现 `DiagramSvg`。

## 支持对象

- 点、线段、直线、射线、向量、圆、椭圆、多边形/三角形。
- 函数 `f(x)=...`：取 XML 表达式，由安全表达式求值器采样。
- 切线 `Tangent`：取切点与直线系数，转成切点附近的短线段，避免切线穿过曲线。
- 交点 `Intersect`：GeoGebra 已算出点坐标，直接转点。
- 垂直平分线 `PerpendicularBisector`、过点垂线/平行线：`PerpendicularLine` / `Line(Point,Line)`。
- 嵌套命令由后端展开成命名中间对象（`mg_1=PerpendicularBisector(A,B)`）再下发。
- 不支持的对象跳过；没有任何可渲染对象时显示图解失败，不显示 GeoGebra 画布。

## 命令校验与名称

- 白名单是**真实 GeoGebra 命令名**，不是模型习惯的别名：`PerpendicularLine`、`PerpendicularBisector`、`ParallelVector`；`Perpendicular`、`ParallelLine` 在 Applet 里不存在。
- `evalCommand` **区分大小写**：`Midpoint(A,B)` 有效，`midpoint(A,B)` 无效。
- 输入宽松、输出严格：模型可写简写/小写，后端 `_geo_apply_aliases()` 统一改成官方命令名与官方大小写后再下发。
- 后端递归检查嵌套调用名、自引用、禁用词、换行/分号/超长；嵌套命令展开后仍必须 ≤30 条。
- 前端 `geogebraWhitelist.ts` 再做一层兜底，且**与后端同一套约定**：先按同一张
  大小写表/别名表把命令名归一化成官方写法（小写、`Perpendicular`、`Parallel` 都改得对），
  再按白名单放行；只有禁用词、换行/分号、超长、未知名（含未知名嵌套调用）才单条丢弃。
  两边的命令表与别名表由 `backend/tests/test_geogebra_whitelist_parity.py` 强制一致。
- 已知能力缺口（白名单里有、但转换器目前不产出形状）：`Ellipse`（圆锥曲线只转圆）→ **本轮已支持椭圆**；
  `Cylinder`/`Cone`（3D XML 是 `quadriclimited` 这种曲面，按设计不转网格）。
  `PerpendicularVector` 的**自由向量**本轮已支持（XML 里没有 startPoint，起点按原点画）。
  注意 `ParallelVector` **不是真实命令**（实测 Applet 对它不产出任何几何），已从前后端白名单移除。
  用例见 `browser_diagram_checks.py` 的 `probe-*` 与 `dump-*`。
- 2D 点 XML 使用齐次坐标 `(x:y:z)`：转换器按 `z` 归一，交点 `(1,1,2)` 是 `(0.5,0.5)`；不归一会与端点重合被去重。
- 退化视口（只有一个点）按点量级补方形视口，避免直线被裁没。

## 引擎开关

```env
MG_DIAGRAM_ENGINE=geogebra
```

默认 `legacy`。GeoGebra 规划失败、命令校验失败或前端转换失败都会回退旧管线。
3D 内核只接实数三维可精确构造对象：点、线、段、向量、平面、球、多边形。
参数曲面 / 梯度 / 抛物面等仍由旧表达式采样 + Three.js 处理；`Surface` 命令会被主动拒绝并回退。
3D XML 的曲面元素 `surfacecartesian3d` 不直接给网格，因此不硬转。

## 前端加载

- 脚本地址默认 `https://www.geogebra.org/apps/deployggb.js`。
- 自托管时设置 `VITE_GEOGEBRA_BASE` 为 `deployggb.js` 的完整地址。
- Applet 多版本验证：`browser_diagram_checks.py --check ggb --ggb-url <URL>` 在首次转换前注入 `window.__MG_GGB_URL`，每个版本单独跑 35 组。
- Applet 离屏尺寸 640×480，单例串行复用；每次转换先清空构造。
- Applet 加载超时 25 秒；加载失败只影响当前图解，不阻塞正文。
- 转换结果再走一次 `parseDiagramSpec`，限制节点/形状/点数。

## 安全与许可

- 后端和前端都有命令白名单；禁止 `Execute`、JavaScript、文本、图片、网络、导出等。
- 命令不能包含换行、分号或超长内容。
- GeoGebra 对非商业使用免费；商业使用需按官方许可确认。页面不展示 GeoGebra 品牌。
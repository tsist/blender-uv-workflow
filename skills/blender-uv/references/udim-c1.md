# C1 UDIM 排布与验收

在独立 `uv.run` 请求内使用 `operation: "udim_pack"`。提供 `source_layers` 的完整对象到 UV 层映射、`width`、`height`、`border_px`、`margin_px`。结果写入新 `UVW_*` 层。按 `OBJECT`、`MATERIAL` 或 `FACE_BUDGET` 指定页面分组。材质交界应先切成独立岛，面数预算须容纳一个完整岛或复用组。

```json
{
  "version": "1.0",
  "operation": "udim_pack",
  "scene": "Scene",
  "view_layer": "ViewLayer",
  "candidate": "atlas",
  "objects": ["Bracket_L", "Bracket_R", "TubeBand"],
  "source_layers": {
    "Bracket_L": "UVSource",
    "Bracket_R": "UVSource",
    "TubeBand": "UVSource"
  },
  "width": 1024,
  "height": 512,
  "border_px": 8,
  "margin_px": 8,
  "udim": {
    "by": "MATERIAL",
    "first_tile": 1001,
    "equalize": "AREA_WEIGHTED",
    "symmetry": { "axis": "X" },
    "rectify": { "TubeBand": [0] }
  }
}
```

`equalize: "REFERENCE"` 用 `reference: {"object": "...", "face": 0}` 指定参考岛。绝对目标密度用根层 `density_px_m` 和 `udim.scale: false`；图块容纳不足时需要调整密度、分组或分辨率。旋转按图块像素尺度处理。世界镜像默认过原点，可通过 `origin` 指定以米为单位的平面位置。只有两个方向均匹配且有唯一整岛面角对应时才创建堆叠组。拉直以每个完整四边面岛内的一个面作为原生 Follow Active Quads 种子。

用 `uv.inspect` 并传 `udim: {"layer": "..."}` 获取已保存层的逐图块检查。已有层通过 `copy_uv` 或 `transfer` 的 `udim: {}` 读取，分别写到新的候选层；单独的 `lightmap` 仍使用单位图幅。辅助 UV 层须另起名称以保留现有贴图和渲染层绑定。

`uv-report.json` 的根 `udim` 保持 C1 四键，供 `blenderctl qa --uv-report` 直接读入。`tile_resolution` 保留整数宽度。兄弟字段 `udim_measurements.tile_size_px` 给出完整 `[宽, 高]`，逐图块的 `min_border_px_fraction`、`min_gap_px_squared_fraction`、`overlap_area_uv2_fraction` 以 `[分子, 分母]` 表示。确定属于同一声明复用组的不同岛可重叠。同岛内的折叠仍参与质检。对实际图像制作使用 Blender TILED 类型、`<UDIM>` 占位符和报告中的图块编号。

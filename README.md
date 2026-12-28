# BIM-GO

**Revit → WEB3D GLB 无损数据资产工作台** · 本地离线运行，中文属性与标准配色直接写入 GLB extras，供数字孪生 / WEB3D 直接复用。

## 核心能力

- **全量无损中文属性**：REVIT 内置参数、共享参数、族参数全量提取，按原生 `m_groupElemId` 分组（文字 / 机械 / 约束 / 尺寸标注 / 机械-流量等），单位统一换算为 mm / m² / °C / 度，英文名与中文名并存。
- **系统分类与精确着色**：离线从 RVT 原生 `RbsSystemType.m_basicSystemType` 还原「系统分类」，按《青岛数网BIM建模标准》63 类 RGB 烘焙 `baseColorFactor`；IFC4 系统归属与黄蓝机电色同步保留。
- **三条离线属性通道**：RvtIO `ParameterDefinitions` 全量解析 + 原生对象记录几何/水力兜底 + 系统分类枚举；无需打开 Revit 即可拿全字段。
- **转码与预览**：多模型队列并行、逐行 FBX 补面、阶段进度、SHA256 缓存复用、四档减面（preserve / balanced / aggressive / ultra）；预览器自动性能模式，大模型稳定 60 FPS，一体化胶囊坞集成几何统计与实时遥测；点击模型构件自动在项目浏览器展开并定位对应节点，同一位置再次点击可穿透玻璃/在重叠构件间循环切换；非 Revit 通用 GLB 按原始节点层级展示组件组（如整台显示器可整件选中）。
- **轻量交付**：零 CDN、零构建，离线 Three.js r128。

## 快速开始

1. 双击 `启动BIM_GO.bat`（默认 `http://127.0.0.1:8765`，端口占用自动顺延）。
2. 打开 `/convert.html` 上传 `.rvt`，勾选 FBX / 减面预设，转码完成后自动进入预览。
3. 修改代码或升级后须重启服务才会生效。

## 目录

| 路径 | 说明 |
|---|---|
| `server.py` | 本地转码 / 缓存 / 预览服务 |
| `bin/cli/RVTconverter.exe` | DDC RVTconverter 引擎（社区版，商用需授权） |
| `bin/*.py` | 属性提取、单位换算、系统着色、IFC、FBX 修补、减面、兜底引擎 |
| `web/` | 转码工作台与首页 |
| `preview/` | Three.js 预览器、构件树、元素检查器、离线依赖 |

详细版本记录见 `更新日志.txt`，使用说明见 `README.txt`。

# 独立仓库与发行来源

本仓库管理 UV 插件和配套技能。0.9.0 在 0.8.8 基础上新增纯 NumPy 无头拓扑无关矩形化内核（`conform_math.py`）、`conform_box` / `trim_fit` 编辑动作、声明式 `TRIM_SHEET` 策略校验与侧栏界面同步。当前发行附件校验值见仓库根目录 `SHA256SUMS.txt`。

- `tools/uv_workflow_addon/` 包含 60 个生产成员（含 `_ui_kit/` 与新增 `conform_math.py`，以及完整 `LICENSE` 与 `NOTICE.md`）。
- `skills/blender-uv/` 包含主技能、配套参考手册与 `LICENSE`；原工作流文档在 `docs/cli/UV工作流.md`。
- 有限可移植测试从原项目复制。依赖完整 CLI 的旧整套验收没有伪装成独立插件测试。
- 本地游戏资产、工程、审计原文、WM、配置和凭据不分发。技能内仅保留原有历史证据路径与限制说明。

## 0.8.7 历史发行资产

| 公开附件 | SHA-256 |
| --- | --- |
| `uv-workflow-0.8.7.zip` | `c37a0afdd04e62d38968adbb18b8c9c5607799c3e343197366ac6cdcbe8c2065` |
| `blender-uv-skill-20261117.zip` | `1e762d7c9dce95ca2bf6e0403f0ba34044e5b4935b31ad69e4551f59301058ad` |

两份附件只更改下载文件名；没有重写原 ZIP。GitHub 自动生成的 Source code ZIP 是整个仓库，不是可安装扩展。

## 从源码构建

```text
python scripts/build_release.py --output <一个尚不存在的目录>
```

脚本将插件顶层生产文件组成标准扩展 ZIP，将完整技能、工作流文档和许可证组成技能 ZIP，并写入该次构建的 `SHA256SUMS.txt`。输出目录已存在时拒绝，避免覆盖旧包。

本脚本固定成员顺序、时间戳与权限以便同一 Python/zlib 环境内重复构建。它不声称复原冻结发行包的历史 ZIP 压缩元数据。解压后生产文件与技能内容对应；由脚本生成的包应使用它同时生成的校验值，不套用上表的冻结 ZIP 哈希。

本次完整 CLI 未在这里再发布。使用技能中的 CLI 流程前须取得匹配的完整项目，并从实际 `uv describe` 核对版本和实现身份。

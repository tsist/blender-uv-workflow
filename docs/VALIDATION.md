# 验证范围与复现条件

## 已有本地验证

0.9.0 在 Windows / Blender 5.3.0（`02f0899d78e3`）完成全量验证：宿主端 87 项单元测试（含 20 项 `test_conform_math.py` 纯 NumPy 矩形化/多边形/镜像绕序/角部释压/PCG 测试、10 项 `test_uv_trim_sheet.py` 条带契约与配方测试及 57 项既有回归）全部通过；真实 Blender 5.3.0 经公共 CLI 跑通双孔弯曲三角面板、8 角 T 形全三角裁片、切角三角压条、以及 3 岛模块化窗框 Trim Sheet 正反例（含省略默认留白、用途配方绑定、光照 UV2 共存、越界 12 px 事务拦截回滚与独占 `pack` 拒收），全部经独立只读冷重开验证通过，并验证插件注册与反注册无残留。

0.8.8 在独立配置验证 Windows / Blender 5.2.1 LTS（`9e2066aef7ef`）与 5.3.0（`02f0899d78e3`）。从 ZIP 安装启用，对启动场景立方体执行 SMART 展开和重新检查，逐值核对原 UV，然后保存候选并在另一 Blender 进程重新验证。

两版运行 `tests/blender_pack_margin_regression.py` 的七个现有夹具。测试核对像素边距、正方与长方布局、锁定岛、密度保持和部分选择。部分选择夹具保留预期重叠并要求报告指出重叠。用 Blender 的 `--background --factory-startup --disable-autoexec --python-exit-code 23 --python` 指定该脚本即可复跑。

Linux Blender 5.3.0（`02f0899d78e3`）上，开启缩放的正方形手动打包在这组夹具上曾卡在原生 CONCAVE 算子中。该分支针对这一操作采用 AABB。七个夹具均完成了原有的独立间距和保护断言，包含锁定岛、固定密度和部分选择。

下表记录 0.8.7 在 5.2.1 LTS 的既有验证。

| 检查 | 本地结果 | 证据边界 |
| --- | --- | --- |
| 隔离安装包的报告类型回归 | 33 项通过 | 检查非法类型、后续样本、合法 True/False 与状态；不是完整 schema 校验 |
| 既有报告完整性回归 | 7 项通过 | 有限拒绝条件；不是任意恶意报告防伪认证 |
| 完整 CLI 的 batch 回归 | 14 项通过 | 来自完整本地 CLI，不在独立插件仓库中伪装复现 |
| 实际可见 GUI | 合法通过 → 非法整数拒绝并清缓存 → 合法恢复 | 同时实际选择 SMART_REPAIR；选择菜单不构成新资产的算法质量验证 |
| 安装包身份 | 32 个插件成员与工作区、隔离启用模块一致 | 公开仓库新增的 README、打包脚本和测试不改变生产模块 |
| 数据保护 | 测试副本磁盘身份及全局配置指纹保持 | 自有测试 Blender 正常退出；无生产资产随包分发 |

这些是发布者在原环境的有限运行结果；原始界面截图、报告、工程与审计未上传。本文件不是对这些私有证据的公开可重复性承诺。技能中的旧失败案例保留为历史，不应读作当前版本的新失败。

## 0.9.0：Linux 矩形与 Trim 条带另存

在 Linux x86-64、Blender 5.3.0 构建 `02f0899d78e3`，从原仓库打包并在独立
偏好配置中安装启用扩展。用公共 `bpy.ops.uvw` 操作复制现有 UV、在编辑模式选岛，
再分别执行 `conform_box`（指定 UV 矩形）与 `trim_fit`（水平带，4 像素留白）。
两份候选通过各自的数值检查并另存。分别在两个新 Blender 进程打开，逐角点核对目标
范围与绕序、未选岛、原 UV 层与固定点、渲染 UV 和几何不变。条带分配随候选重开；
未声明 TRIM_SHEET 时拒绝操作，候选 UV 不动。程序核对源文件及冷读候选的 SHA-256。

```sh
python3 -B tests/blender_linux_saved_edits.py --blender /absolute/path/to/blender \
  --output /absolute/path/to/new-evidence-directory
```

本回归覆盖所测两项已安装扩展的公开操作及文件交接；不新增或认证共享
`blenderctl uv run` 的 Linux 保存路由，也不认证所有复杂网格或界面事件。

## 仓库可运行的检查

使用带 NumPy 的 Python（例如 Blender 随附 Python），在仓库根运行：

```text
python -B -m unittest discover -s tests -p "test_*.py"
```

这是宿主无关的有限数学/契约回归（覆盖 `test_conform_math.py` 与 `test_uv_trim_sheet.py` 共 30 项），不需要 `bpy`，也不能代替 Blender GUI 或生产质量验收。

独立 Blender 的打包间距回归使用程序生成的小型网格，不使用商业资产：

```text
blender --background --factory-startup --python tests/blender_pack_margin_regression.py -- <新的结果JSON绝对路径>
```

`tests/blender_uv_report_types.py` 保留 0.8.7 的原运行测试入口。它需要实际 `uv.inspect` 磁盘回执与对应工程（`--inputs`、`--out`、`--phase after`），不是免输入的独立测试。输入 JSON 包含 `small_exact`、`exclusive`、`bevel_unknown` 三个回执路径，分别覆盖显式候选复用、独占布局和未决最终表面；具体约束以脚本为准。先由匹配的完整 CLI 在自己的测试工程生成回执，不使用伪造报告替代源绑定；本仓库不附带原测试工程或私有回执。

## 发布验证

发布时核对全部复制源文件与原交付的身份、技能相对链接、32 成员插件 ZIP 和技能 ZIP 的内容、公开 Git 树、发行附件的远端大小与 SHA-256。发行资产只是重命名，ZIP 原始字节保持不变；源码与技能没有借分仓升版。

## 未覆盖

本次发布没有新增引擎消费认证、动画全姿态质量验证、任意资产通用解包保证、完整 PBR/LOD/mip/压缩验收或跨版本兼容矩阵。数值、图像与用途批准继续分开记录。

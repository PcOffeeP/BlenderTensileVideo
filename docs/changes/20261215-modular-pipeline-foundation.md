# 可组合虚拟拉伸管线底座与首批 3 标杆物理刚体验真（Milestone 1）

## 一句话总结

原先按示例分散编写的试制脚本无法面向 10 类 64 项参数（`A1–J8`）自由拼装，且碳纤维复材断裂存在非物理柔性扭曲摆动；本次在 `pipeline/` 下建成正交 5 积木 + 6 解耦子模块 + 双物理求解器（CalculiX 3D `C3D8I` 有限元与库仑接触/层合渐进损伤）+ Blender 5.2.1 Bullet 刚体崩断的可组合 Python 包，彻底消除手写弯曲与正弦摇摆，并在独立目录 `_work/modular-pipeline/` 端到端重跑首批 3 条 600 帧成片及左右实时曲线核验片。

## 提交步骤清单

- [x] Step 1 (`d5bceae`): 登记 `_work/modular-pipeline/` 渲染试制目录占用声明并开启 Draft PR #9 占坑（不触碰 `datasets/*`、`review/*` 及在途 PR #8 的 `_work/eval36/`）。
- [x] Step 2 (`854b2bf`): 落盘 10 类 64 项正交可组合架构与物理约束设计规范（`docs/composable-virtual-video-architecture.md`）。
- [x] Step 3 (`858b830`): 实现 `pipeline/` 可组合子模块（`blocks`、`presets`、`solvers`、`trajectories`、`fracture_rb`、`studios`、`renderer`、`cli`）、19 份原子 JSON 积木/组合预设包与离线单测（`tests/test_composable_pipeline.py`），同步接入 `.github/workflows/pr-checks.yml`。
- [x] Step 4 (`1d56c18`): 修复首轮 `pr-guard-review` 与云端审查发现的全部边界问题（禁止 Track 2 借用 1B 禁训轨迹底座、重映射完整保留多步断束与等长 `.npz` 通道、对齐 `G4` 为精确完全分离帧并支持任意 `progression_frames`、三维等长铰链旋转消除剥离片虚伸长、随载荷峰值自适应缩放分层检测阈值并支持未破坏层合板、支持非对称标距与偏心缺陷三维有限元场求解提取 `D6`、金属 `local_neck_ratio <= 0.85` 颈缩预警时刻 `F396/13.2s` 与完整 `SourceTimeline` 字段兼容、成片/遥测与轨迹配置 SHA-256 强绑定、CLI `render --overrides` 透传与物理变更拦截、单柱悬臂机架与销轴夹具独立三维装配、以及 `pipeline/__init__.py` 惰性加载），同步重刷 `_work/modular-pipeline/` 全套成片与时间轴。
- [x] Step 5 (`b89dd8e`): 修复第 2 轮 `pr-guard-review` 指出的 9 项组合边界问题（局部载荷基线与多帧累计降幅识别 `1%–4%` 小幅分层、首次存活承载截面损失零延迟定位 20 步逐束断裂起点并拒绝超束数 `progression_frames`、Track 2 重映射真实执行 `coasting_disp_mm` 续行位移并继承底座断束物理种子 `basis_physics_seed`、`--spec-json` 与 `--overrides` 统一合并并仅豁免 Track 2 重映射 `trigger_s`、`build_downstream_timeline_entry` 缺失曲线时对局部颈缩金属显式报错防早标、`sync-video` 合成前仅校验主片并在合成后校验新联动片、`render` 关键帧预览在轨迹/配置/磁盘成片哈希一致时保留既有 `mp4_sha256`、断后标距线按相对断口位置归属上下残段保持间距恒定、以及有限宽度剥离铺层与断茬完整三维 `SO(3)` 正交铰链旋转消除横向剪切），补齐全部回归单测并重刷 `_work/modular-pipeline/` 成片与哈希凭证。
- [x] Step 6 (`09ef45a`): 修复云端审查增量指出的 6 项物理与配置边界（多级分层开启时保持前序已开铺层 100% 张角不回缩、正常夹紧金属/复材上夹头位移扣除机架柔度 `F/K_m` 消除夹口伪滑移、CalculiX 完整断裂强制核验真应变达到 `failure_true_strain`、Track 2 重映射按显式时间通道名过滤保护与总帧数同长的空间网格数组 `zs`、显式拒绝 Milestone 2 尚未启用的非默认运动轴/双向对拉及遮挡失焦成像异常、支持 ≥3 帧紧邻双级分层识别），补齐 226 项单测并刷新受影响成片。
- [x] Step 7: 修复第 3 轮复审指出的 3 项边界（支持 `1.5s` 低载早期分层检出、Track 2 重映射在落盘前投影并保证多层分层 ≥3 帧间距且空间不足时先报错不写脏文件、禁止输入配方手工传入或跨池注入 `basis_physics_seed`），通过 227 项单测。

## 准入检查实测结果

- **Python 生成器与管线语法校验（`py_compile`）**：`generator/` 与 `pipeline/` 共 **69 个** `.py` 文件全部编译通过（0 错误）。
- **元数据、清单与预设包 JSON 合法性校验（`datasets/`、`review/`、`generator/`、`pipeline/`）**：共 **147 个** `.json` 文件全部 `json.load` 解析通过。
- **静态架构、无三方包隔离与自动化单测门禁**：
  - `python3 -B -S -m pipeline.gates.anti_leakage --check-plans`：纯标准库解释器（`-S` 无 NumPy）下零破坏通过；
  - `python -m pipeline audit`：`ok = true`，64 项参数（`A1–J8`）1 对 1 完整映射，Train/Val 四类资产池互斥校验全绿，4 份预置组合配方校验通过；
  - `pytest -q -m "not blender"`：**227 passed, 2 deselected**；
  - `pytest -q tests/test_composable_pipeline.py -m blender`：**1 passed**（实机无头 Blender 5.2.1 核验单柱悬臂机架 `Train_SingleCantileverCol`、销轴夹头 `Train_LowerGrip_ClevisPin` 独立装配，以及非对称标距 `[5, 45] mm` 断后残段恒间距回调）。
- **视频/样本物理与目视核对（产物位于 gitignored `_work/modular-pipeline/`，均带 `trajectory_sha256` / `render_spec_sha256` / `mp4_sha256` 三重哈希绑定）**：
  1. **`t1a_metal_ductile_fea`（Track 1A · 金属延性颈缩）**：CalculiX 2.23 三维 `C3D8I` 77 步收敛，二分截断于真应变 `0.800000`（峰值载荷 `16.3386 kN`、`UTS = 435.70 MPa`），从三维场实测回填 `D2–D6`；导出时间轴按 `local_neck_ratio <= 0.85` 精确定位颈缩预警起点 `F396`（`13.20 s`），`F434/F435` 断裂分离，并经 `pipeline.export.streaming.target` 全截点消费通过。
  2. **`t1b_anom_unclamped_slip`（Track 1B · 未夹紧库仑粘滑）**：纯数值 CSV 盲反演识别 `F79` 起滑、`20` 个粘滑锯齿周期、`F479` 完全滑出归零；画面保留标准双标距细线与哑光夹口咬痕带，时间轴经 `target` 与 `reserved_truth` 消费通过。
  3. **`t1b_anom_cfrp_delam`（Track 1B · 碳纤刚性直楔分层与 Bullet 刚体崩断）**：断前弹性存储应变能 `26.617 J`，`F318`/`F363` 外层有限宽度铺层执行完整三维 `SO(3)` 正交刚性直楔旋转（全部角点对角线误差 `< 1e-10 mm`、正交边点积 `== 0.0`，零鼓肚弯曲与零横向剪切），`F409–F411` 逐束 1 帧瞬时刚性崩断并于精确 `G4 = 13.70 s`（`F411`）完全失去贯通承载，释放 **14 根** `ACTIVE` Bullet 刚体碳纤碎丝（14/14 在光学台面/下夹头完全落定静止，末速度 `0.00000 m/s`）；上下夹持参差硬直残茬实测直线度偏差 `0.00000000 mm`、断后局部摆动位移 `0.00000000 mm`。
  4. **`vtrain_track2_metal_ductile_45s`（Track 2 · 变形场重映射）**：严格校验仅允许借用 `1A` 训练底座（拒绝 `1B` 禁训底座），在 `< 0.5 s` 内重映射为 `45.0 s / 1,350 帧` 轨迹并保持全部 `.npz` 逐帧通道等长同步。

## 重点审查与风险提示

- **涉及范围**：新增 `docs/composable-virtual-video-architecture.md`、`pipeline/{blocks,presets,solvers,trajectories,fracture_rb,studios,renderer}/`、`pipeline/{cli.py,__main__.py}`、`tests/test_composable_pipeline.py`，更新 `pipeline/{__init__.py,README.md}`、`.github/workflows/pr-checks.yml` 与本变更单；`generator/`、`datasets/`、`review/` 保持只读零改动。
- **需要重点核对的点**：Track 1B 禁训轨迹底座隔离、复材 `G4` 精确分离帧对齐与三维等长旋转、成片与轨迹配置 SHA-256 绑定及完整 `SourceTimeline` 消费兼容性。
- **已知边界 / 待后续跟进**：`局部破坏但仍连接`（三维预置缺口裂口张开 `A09`）、高分子超弹性大伸长、Voronoi 多面体爆炸碎裂与合成器拍摄异常已在 `validator.py` 显式设防，待用户确认本轮碳纤刚性崩断成片后于 Milestone 2 横向扩展。

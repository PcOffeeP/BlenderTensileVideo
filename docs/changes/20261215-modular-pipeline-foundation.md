# 可组合虚拟拉伸管线底座与首批 3 标杆物理刚体验真（Milestone 1）

## 一句话总结

原先按示例分散编写的试制脚本无法面向 10 类 64 项参数（`A1–J8`）自由拼装，且碳纤维复材断裂存在非物理柔性扭曲摆动；本次在 `pipeline/` 下建成正交 5 积木 + 6 解耦子模块 + 双物理求解器（CalculiX 3D `C3D8I` 有限元与库仑接触/层合渐进损伤）+ Blender 5.2.1 Bullet 刚体崩断的可组合 Python 包，彻底消除手写弯曲与正弦摇摆，并在独立目录 `_work/modular-pipeline/` 端到端重跑首批 3 条 600 帧成片及左右实时曲线核验片。

## 提交步骤清单

- [x] Step 1 (`d5bceae`): 登记 `_work/modular-pipeline/` 渲染试制目录占用声明并开启 Draft PR #9 占坑（不触碰 `datasets/*`、`review/*` 及在途 PR #8 的 `_work/eval36/`）。
- [x] Step 2: 落盘 10 类 64 项正交可组合架构与物理约束设计规范（`docs/composable-virtual-video-architecture.md`）。
- [x] Step 3: 实现 `pipeline/` 可组合子模块（`blocks`、`presets`、`solvers`、`trajectories`、`fracture_rb`、`studios`、`renderer`、`cli`）、19 份原子 JSON 积木/组合预设包与离线单测（`tests/test_composable_pipeline.py`），同步接入 `.github/workflows/pr-checks.yml`。
- [x] Step 4: 基于 `python -m pipeline {solve,render,sync-video}` 在 `_work/modular-pipeline/` 完成首批 3 条标杆及 Track 2 变形场重映射实测、6 条 600 帧成片/实时曲线片编码核验与抽帧目视确认，补齐变更单实测记录。

## 准入检查实测结果

- **Python 生成器与管线语法校验（`py_compile`）**：`generator/` 与 `pipeline/` 共 **69 个** `.py` 文件全部编译通过（0 错误）。
- **元数据、清单与预设包 JSON 合法性校验（`datasets/`、`review/`、`generator/`、`pipeline/`）**：共 **147 个** `.json` 文件全部 `json.load` 解析通过。
- **静态架构与离线测试门禁**：
  - `python -m pipeline audit`：`ok = true`，64 项参数（`A1–J8`）1 对 1 完整映射，Train/Val 四类资产池互斥校验全绿，4 份预置组合配方校验通过；
  - `python -m pipeline.gates.anti_leakage --check-plans`：既有静态计划校验保持零破坏兼容通过；
  - `pytest -q -m "not blender"`：**215 passed, 1 deselected**（含 64 参数完整性、1A/1B 禁手填 `D2–D6`、高刚度材料禁弯曲/禁摇摆红线、跨池资产/镜头拦截、盲抹 `curve_regime` 纯数值 CSV 反演、刚性直楔与断后残茬二阶曲率 `< 1e-10 mm` 及断后零位移、Bullet 动能预算上限、固定列宽 Fortran `.frd` 紧邻负指数解析与 Track 2 免 FEA 轨迹重映射）。
- **视频/样本物理与目视核对（产物位于 gitignored `_work/modular-pipeline/`，不入 Git）**：
  1. **`t1a_metal_ductile_fea`（Track 1A · 金属延性颈缩）**：CalculiX 2.23 三维 `C3D8I`（1,280 单元 / 1,845 节点）77 步收敛（26.73 s），二分截断于真应变 `0.800000`（峰值载荷 `16.3386 kN`、`UTS = 435.70 MPa`），自动回填 `D2–D6`（最小截面比 `0.4480`）；`960×720` 纯净片与 `1600×720` 联动片均为 `600` 帧 H.264 `yuv420p`，收腰平滑、45° 剪切杯锥断口清晰、断后上残段刚性续行无回缩畸变。
  2. **`t1b_anom_unclamped_slip`（Track 1B · 未夹紧库仑粘滑）**：纯数值 CSV 反演识别 `F79` 起滑、`20` 个粘滑锯齿周期、`F479` 完全滑出上夹口归零；画面仅保留标准双标距细线与哑光夹口咬痕带，滑出过程与位移-伸长分叉曲线逐帧同步。
  3. **`t1b_anom_cfrp_delam`（Track 1B · 碳纤刚性直楔分层与 Bullet 刚体崩断）**：断前弹性存储应变能 `26.617 J`，`F318`/`F363` 外层铺层严格按刚性直楔微折角裂开（零鼓肚弯曲），`F411–F413` 瞬时刚性崩断并释放 **14 根** `ACTIVE` Bullet 刚体碳纤碎丝（总初始动能 `0.000158 J <<` 上限 `7.453 J`），14/14 碎丝在真实重力下碰撞下夹头与光学台面后完全落定静止（末速度 `0.00000 m/s`）；上下夹持参差硬直残茬实测直线度偏差 `0.00000000 mm`、断后局部摆动位移 `0.00000000 mm`。
  4. **`vtrain_track2_metal_ductile_45s`（Track 2 · 变形场重映射）**：免重跑 CalculiX，在 `< 0.5 s` 内将 1A 有限元轨迹包重映射为 `45.0 s / 1,350 帧` 轨迹并通过全部力学守恒校验。

## 重点审查与风险提示

- **涉及范围**：新增 `docs/composable-virtual-video-architecture.md`、`pipeline/{blocks,presets,solvers,trajectories,fracture_rb,studios,renderer}/`、`pipeline/{cli.py,__main__.py}`、`tests/test_composable_pipeline.py`，更新 `pipeline/{__init__.py,README.md}`、`.github/workflows/pr-checks.yml` 与本变更单；`generator/`、`datasets/`、`review/` 保持只读零改动。
- **需要重点核对的点**：5 块正交配置积木对 `A1–J8` 共 64 项参数的覆盖与跨块约束、1A/1B 求解器回填 `D2–D6` 守卫、高刚度脆性/碳纤刚性直楔与 Bullet 刚体烘焙/回放确定性、以及 Train/Val 物理互斥分池校验。
- **已知边界 / 待后续跟进**：本 PR 完成可组合底座与首批 3 类标杆（延性颈缩、未夹紧粘滑、复材分层刚性崩断）及 Track 2 轨迹复用；待用户确认本次重渲的碳纤刚性崩断动态成片后，下一阶段（Milestone 2）在同一积木底座上横向扩充高分子超弹性大伸长、陶瓷三维缺口局部开裂、Voronoi 多面体爆炸碎裂、合成器失焦/遮挡及成对反事实批产预设，并归档清理早期 Phase 1/2 过渡模块。

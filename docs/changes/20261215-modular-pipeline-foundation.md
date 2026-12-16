# 四层解耦虚拟拉伸管线底座与方案 B 双真物理求解器（CalculiX + OpenCourant）收口（Milestone 1）

## 一句话总结

在 `work/modular-pipeline`（PR #9）中彻底清除早期遗留的旧 `pipeline/` 6 个子目录及 3 个老单测，将 `pipeline/` 重整为严格单向依赖的四层解耦架构（`spec → solvers → timeline + post_fracture → studio + render + verify`），并按**方案 B（CalculiX 2.23 + OpenCourant ARM64 容器黄金搭档）**彻底淘汰所有手写近似物理求解器：连续体金属颈缩保留本机 CalculiX 2.23 `C3D8I`，未夹紧库仑粘滑拉脱与 4 层碳纤内聚力分层崩断全部切换为 OrbStack 原生 `linux/arm64` OpenCourant 显式有限元容器实算，并在 `_work/modular-pipeline/` 完成 3 条 600 帧成片、1600×720 动态红点同步核验片与视觉目视质检。

## 提交步骤清单

- [x] Step 1 (`d5bceae`): 登记 `_work/modular-pipeline/` 渲染试制目录占用声明并开启 Draft PR #9 占坑（不触碰 `datasets/*`、`review/*` 及在途 PR #8 的 `_work/eval36/`）。
- [x] Step 2–7 (`854b2bf`..`b95e4d4`): 首版 64 项参数可组合管线及 3 轮审查边界加固。
- [x] Step 8 (`1bb852a`): 彻底删除 `main` 遗留的旧 `pipeline/` 6 个目录（`assets/ engines/ export/ gates/ schema/ run_batch.py`）与 3 个老单测；重构为四层严格单向解耦架构（`ExperimentSpec` 物理因 vs `ProductionSpec` 导演拍摄工具解耦、AST 单测守卫 `render/post_fracture/studio` 零反向导入 `solvers`、新增 `validate_batch_diversity` 机械禁止“物理不变只换背景”重复扩批、保留全部场景资产并支持 `randomize_studio_for_sample` 同步随机化）。
- [x] Step 9 (`1364131`): 按方案 B 完成 `pipeline/solvers/opencourant.py` 真实容器闭环（锁定 `docker.io/opencourant/opencourant:latest` ARM64 镜像 digest `sha256:b3f042fe55bd856476bd1acc8ba9c55faa3f964e9d53b53eba3b3c7de5e4e874`，自动兜底 OrbStack Docker 路径，严格遵守 `/INTER/TYPE7` 禁混 `/DT/AMS`、`mpi_ranks <= 8`、断前 `KE/IE <= 5%` 能量门禁与原生 `/PROP/CONNECT` + `/MAT/LAW59` + `/FAIL/CONNECT` 卡片）；彻底删除手写模型 `slip_contact.py`、`laminate_tows.py` 及其 legacy 预设（`SOLVER_REGISTRY` 仅留 `calculix` 与 `opencourant`）。
- [x] Step 10: 修复首轮 `pr-guard-review` 提出的全部 7 项 `BLOCK` 边界问题并补齐回归单测（`64 passed`）：(1) CFRP 断前准静态能量门禁改由独立载荷跌落历史定界，杜绝单点断前高动能自截断绕过；(2) CFRP 完全断裂改要求尾段持续低于阈值不回弹，拒绝瞬时归零后重载误判；(3) 未夹紧粘滑求解网格 Z 轴对齐渲染器几何契约（自由段 `[-L/2, +L/2]` + 上夹口夹持段 `[+L/2, +L/2+embed]`）；(4) `PhysicalTrajectory` 落盘 `solver_config`，重排与校验阶段通过 `ensure_solver_compatible` 阻断求解参数漂移或收紧 `max_ke_ie_ratio` 绕过重算；(5) `field_3d` 时间轴锚定 `first_event_s` 并物理区分 `近似匀速` 与 `弹塑双段匀速`，校验器提前拦截未实现速度曲线；(6) 校验器提前拦截 Milestone 1 尚未实现的圆棒与中心孔几何；(7) `check_opencourant_runtime` 对镜像 digest 失配或缺失 `RepoDigests` 严格 fail-closed，并以不可变 `repo@sha256:...` 引用启动容器并记录真实核验 digest。并在 `_work/modular-pipeline/` 重新跑通 3 条标杆真实求解、600 帧成片、同步对比片与目视核查。

## 准入检查实测结果

- **Python 生成器与管线语法校验（`py_compile`）**：`generator/`、`pipeline/`、`tests/` 共 **50 个** `.py` 文件全部编译通过（0 错误）。
- **元数据、清单与预设包 JSON 合法性校验（`datasets/`、`review/`、`generator/`、`pipeline/`）**：共 **147 个** `.json` 文件全部 `json.load` 解析通过。
- **静态架构审计（`python3 -m pipeline audit`）**：`ok = true`，64 项参数（`A1–J8`）1 对 1 全部可解析，Train/Val 四类资产池严格互斥，4 份预置组合配方通过校验且训练池物理指纹唯一（防换皮）。
- **离线自动化单测（零在线 Docker / Blender / CalculiX 依赖）**：`pytest -q tests/test_composable_pipeline.py tests/test_encoders_unit.py tests/test_export_labels_unit.py` **64 passed**（含旧模块退休断言、AST 单向依赖守卫、OpenCourant 原生卡片校验、悬空 docker 软链兜底、TH CSV/VTK 删单元离线解析、以及全部 7 项首轮审查回归守卫测试）。
- **端到端实测成片与视觉目视质检（产物位于 gitignored `_work/modular-pipeline/`，带 `trajectory_sha256` / `render_spec_sha256` / `mp4_sha256` 绑定）**：
  1. **`t1b_anom_unclamped_slip`（OpenCourant ARM64 `/INTER/TYPE7 Ifric=4`，不可变镜像 `opencourant/opencourant@sha256:b3f042...`）**：容器求解 **2.992 s**，自由段 `[-55, +55] mm` + 上夹持段 `[+55, +71] mm` 与渲染器几何严丝合缝，峰值载荷 **4.0815 kN**，在 **`u = 16.1592 mm`（`F455`）精准脱夹归零 `0.000 kN`**，总摩擦耗散能 `64.08 J`；600 帧 MP4（`960×720`）与 `1600×720` 动态红点同步核验片全部通过 `ffprobe` 与目视核查。
  2. **`t1b_anom_cfrp_delam`（OpenCourant ARM64 4-Ply + `/MAT/LAW59` `/FAIL/CONNECT` + Blender Bullet，不可变镜像 `opencourant/opencourant@sha256:b3f042...`）**：容器求解 **14.489 s**，峰值载荷 **28.4488 kN**，独立载荷定界（`pre_failure_end_raw_idx = 116`）断前准静态 **`max(KE/IE) = 0.004193`（`0.42% << 5%`）**，真实删除 **62 个铺层单元 + 46 个内聚力胶层单元**，崩断释能动能比 `23.8%`；Bullet 14/14 碎丝全部落定静止（末速度 `0.00000 m/s`），毛刷直线度偏差 `0.00000000 mm`、断后回摆 `0.00000000 mm`；600 帧 MP4 与同步核验片通过 `ffprobe` 与目视核查。
  3. **`t1a_metal_ductile_fea`（CalculiX 2.23 `C3D8I`）**：求解 **20.993 s**（70 步收敛），峰值载荷 **21.7875 kN**（`UTS = 435.75 MPa`，截断真应变 `0.8000`），NECK 预警 `t_necking_start = 11.133 s`（精准锚定 `first_event_s = 11.2 s`），`F434/F435` 断裂分离；600 帧 MP4 与同步核验片通过 `ffprobe` 与目视核查。

## 重点审查与已知轻度视觉细节披露

- **涉及范围**：删除旧 `pipeline/{assets,engines,export,gates,schema,run_batch.py}` 与 3 个老单测、淘汰 `slip_contact.py`/`laminate_tows.py` 手写求解器；重构 `pipeline/{spec,solvers,timeline,post_fracture,studio,render,verify,presets,cli.py}`、更新 `.github/workflows/pr-checks.yml`、`docs/composable-virtual-video-architecture.md`、`pipeline/README.md`、`tests/test_composable_pipeline.py` 与本变更单；`generator/`、`datasets/`、`review/` 零改动。
- **已知轻度视觉打磨项（非阻塞，后续视觉调优可调参改进）**：
  - `t1b_anom_cfrp_delam` 断后 `coasting_disp_mm = 2.8 mm` 开口相对紧凑，远景视角下上下参差断茬间距较小（特写中清晰可见无穿模）；
  - `t1a_metal_ductile_fea` 颈缩区特写可见轻微网格平直分面感，后续可在 Blender 渲染层补充平滑着色（`shade_smooth`）。

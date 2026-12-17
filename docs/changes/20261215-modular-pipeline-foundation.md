# 四层解耦虚拟拉伸管线底座与双真物理求解器（CalculiX + OpenCourant）收口（Milestone 1）

## 一句话总结

在 `work/modular-pipeline`（PR #9）中彻底清除早期遗留的旧 `pipeline/` 6 个子目录及 3 个老单测，将 `pipeline/` 重整为严格单向依赖的四层解耦架构（`spec → solvers → timeline + post_fracture → studio + render + verify`），并按正式的**双真物理求解器架构（CalculiX 2.23 + OpenCourant ARM64 容器）**彻底淘汰所有手写近似物理求解器：连续体金属颈缩保留本机 CalculiX 2.23 `C3D8I`，未夹紧库仑粘滑拉脱与 4 层碳纤内聚力分层崩断全部切换为 OrbStack 原生 `linux/arm64` OpenCourant 显式有限元容器实算，并在 `_work/modular-pipeline/` 完成 3 条 600 帧成片、1600×720 动态红点同步核验片与视觉目视质检。

## 提交步骤清单

- [x] Step 1 (`d5bceae`): 登记 `_work/modular-pipeline/` 渲染试制目录占用声明并开启 Draft PR #9 占坑（不触碰 `datasets/*`、`review/*` 及在途 PR #8 的 `_work/eval36/`）。
- [x] Step 2–7 (`854b2bf`..`b95e4d4`): 首版 64 项参数可组合管线及 3 轮审查边界加固。
- [x] Step 8 (`1bb852a`): 彻底删除 `main` 遗留的旧 `pipeline/` 6 个目录（`assets/ engines/ export/ gates/ schema/ run_batch.py`）与 3 个老单测；重构为四层严格单向解耦架构（`ExperimentSpec` 物理因 vs `ProductionSpec` 导演拍摄工具解耦、AST 单测守卫 `render/post_fracture/studio` 零反向导入 `solvers`、新增 `validate_batch_diversity` 机械禁止“物理不变只换背景”重复扩批、保留全部场景资产并支持 `randomize_studio_for_sample` 同步随机化）。
- [x] Step 9 (`1364131`): 完成 `pipeline/solvers/opencourant.py` 真实容器闭环（锁定 `docker.io/opencourant/opencourant:latest` ARM64 镜像 digest `sha256:b3f042fe55bd856476bd1acc8ba9c55faa3f964e9d53b53eba3b3c7de5e4e874`，自动兜底 OrbStack Docker 路径，严格遵守 `/INTER/TYPE7` 禁混 `/DT/AMS`、`mpi_ranks <= 8`、断前 `KE/IE <= 5%` 能量门禁与原生 `/PROP/CONNECT` + `/MAT/LAW59` + `/FAIL/CONNECT` 卡片）；彻底删除手写模型 `slip_contact.py`、`laminate_tows.py` 及其 legacy 预设（`SOLVER_REGISTRY` 仅留 `calculix` 与 `opencourant`）。
- [x] Step 10 (`8d2fda2`..`053dd3e`): 修复多轮本地 `pr-guard-review` 提出的全部 11 项边界问题并补齐回归单测（断前独立载荷定界 `KE/IE` 门禁、持续归零断裂判定、粘滑自由段/夹持段几何与渲染器对齐、`solver_config` 溯源与防旧包绕过、`field_3d` 首事件锚定与帧级量化校验、驱动级位移曲线约束、Milestone 1 几何护栏、镜像 digest fail-closed 与不可变 `@sha256` 运行、以及复材 1/2 步脆断与 CalculiX 边界隔离）。
- [x] Step 11 (`06f11b6`..`53bd585`): 逐一修复云端 Codex Bot 9 项 P2 与本地审查边界问题并补齐回归单测（`66 passed`）：(1) 未断裂预览帧下标按总帧数钳制防越界；(2) 未夹紧/未断裂样本校验 `first_event_s` 边界；(3) `field_3d` 与 `multi_tow_rigid` 全面生效三种 `machine_stop_rule`；(4) 金属校验器与渲染器对齐 `imperfection_center_z_mm` 与解得颈缩中心断口面；(5) CFRP 断前剩余承载面积改由与渲染器同源的 `tow_grid_partitions()` 精确计算并在 `PhysicalTrajectory.solver_config` 中绑定 `sample_seed` 防换种错配；(6) 校验器与求解器统一 CFRP `stiffness_drop_frac` 有效区间 `[0.10, 0.36]`（至多 2 阶、零静默裁剪）；(7) CFRP 分层严格由 OpenCourant 实算峰谷掉载驱动（零掉载报错禁回填、全程激活阶段数不超过实测数）；(8) CFRP 时间轴锚定 `first_event_s` 并在投影前守卫全部最小间隔不越过撕裂起点；(9) 未夹紧粘滑改用低质量刚体夹具（`0.002 kg`）、近零附加质量步长（`3.5e-4 ms`）、加密对齐夹持网格（`nz_embed = jaw_nz = 16`）与动力松弛阻尼，直接按真实内能执行严格 **`KE / IE <= 5%`** 准静态门禁（实测 **`max(KE/IE) = 0.042392`**）。
- [x] Step 12 (`3d4ad89` + 终审 4 项 BLOCK & 2 项 NON-BLOCKING 收口): 按用户 PR 评论全局清理 7 处文档/代码/测试中的“方案 B / Plan B”旧称呼升级为正式双真物理求解器架构表述；修复未断裂 CFRP 边界与按分层阶段释放早期碎丝；并逐一修复本地终审指出的 4 项 BLOCK 与 2 项 NON-BLOCKING：(1) CFRP 塌落重采样移除 `0.04 mm` 人为下限与经验补力，严格在真实 OpenCourant 塌落位移区间（`0.016355 mm`）内插值（`F410..F413: 15.64 → 6.72 → 1.63 → 0.00 kN`）；(2) 未夹紧滑移改按持续相对滑移 `>= 0.05 mm` 定位真实起滑步（步 `7`, `0.0621 mm`）而非载荷峰值步（步 `42`），且调度器将 `< f_slip` 帧严格约束在起滑前步，使导出 `unclamped_start_sec` 与真实起滑帧严丝合缝；(3) 求解前校验 `site_class` 与几何位置并拒绝 Milestone 1 不可实现的 `夹口根部`，导出前用实算断口中心复核 `authoritative_site`；(4) `experiment_physics_fingerprint` 对 `int`/`float` 做规范化归一化（拦截 `4` vs `4.0` 伪差异扩批）；(5) 三个渲染分支真实生效 `production.studio.markers`（支持 `无`、`标准双标距细线`、`双标距线+哑光夹口咬痕带` 并拒绝未实现的 `散斑纹理`）；(6) 同步本变更单记录与离线单测至 **71 passed**。

## 准入检查实测结果

- **Python 生成器与管线语法校验（`py_compile`）**：`generator/`、`pipeline/`、`tests/` 共 **50 个** `.py` 文件全部编译通过（0 错误）。
- **元数据、清单与预设包 JSON 合法性校验（`datasets/`、`review/`、`generator/`、`pipeline/`）**：共 **147 个** `.json` 文件全部 `json.load` 解析通过。
- **静态架构审计（`python3 -m pipeline audit`）**：`ok = true`，64 项参数（`A1–J8`）1 对 1 全部可解析，Train/Val 四类资产池严格互斥，4 份预置组合配方通过校验且训练池物理指纹唯一（防换皮，含 `4` vs `4.0` 归一化去重）。
- **离线自动化单测（零在线 Docker / Blender / CalculiX 依赖）**：`pytest -q tests/test_composable_pipeline.py tests/test_encoders_unit.py tests/test_export_labels_unit.py` **71 passed**（含旧模块退休断言、AST 单向依赖守卫、OpenCourant 原生卡片校验、悬空 docker 软链兜底、TH CSV/VTK 删单元离线解析、真实短塌落无补力、起滑早于峰值与 PTS 对齐、`site_class` 校验与导出复核、数值归一化防换皮及 `markers` 开关测试）。
- **端到端实测成片与视觉目视质检（产物位于 gitignored `_work/modular-pipeline/`，带 `trajectory_sha256` / `render_spec_sha256` / `mp4_sha256` 绑定）**：
  1. **`t1b_anom_unclamped_slip`（OpenCourant ARM64 `/INTER/TYPE7 Ifric=4` + `/DAMP/1`，不可变镜像 `opencourant/opencourant@sha256:b3f042...`）**：容器求解 **20.018 s**，自由段 `[-55, +55] mm` + 上夹持段 `[+55, +71] mm` 与渲染器几何严丝合缝，峰值载荷 **9.2668 kN**（步 `42`，线弹性最大引伸计应变 `0.09%`，低于钢屈服极限），纯内能口径准静态能量门禁 **`max(KE/IE) = 0.042392 <= 0.05`（`peak_ke = 0.0723 J`, `peak_ie = 24.73 J`，通过）**，真实起滑步为步 `7`（相对滑移 `0.0621 mm`，对齐 `F78 = 2.600 s`，起滑前全帧 `< 0.05 mm`），在 **`u = 16.2106 mm`（最新重排 `F467`）精准脱夹归零 `0.000 kN`**，总摩擦耗散能 `66.86 J`；600 帧 MP4（`960×720`）与 `1600×720` 动态红点同步核验片全部通过 `ffprobe` 与目视核查。
  2. **`t1b_anom_cfrp_delam`（OpenCourant ARM64 4-Ply + `/MAT/LAW59` `/FAIL/CONNECT` + Blender Bullet，不可变镜像 `opencourant/opencourant@sha256:b3f042...`）**：容器求解 **17.812 s**，铺层厚度 `[0.3024, 0.756, 0.756, 0.3456] mm` 直接联动 `stiffness_drop_frac`，峰值载荷 **27.9727 kN**，独立载荷定界断前准静态 **`max(KE/IE) = 0.021126`（`2.11% << 5%`）**，真实捕获 **`[107, 134]` 两阶实算分层掉载**并锚定至 `delam_drop_frames = [246, 352]`（`F246 = 8.200 s`），塌落区间严格在实算 `0.016355 mm` 位移内无补力插值（`F410..F413: 15.64 → 6.72 → 1.63 → 0.00 kN`），真实删除 **128 个铺层单元 + 96 个内聚力胶层单元**，崩断释能动能比 `24.69%`，断前剩余承载面积精确对齐渲染 `tow_grid_partitions()`；Bullet 14/14 碎丝全部落定静止；600 帧 MP4 与同步核验片通过 `ffprobe` 与目视核查。
  3. **`t1a_metal_ductile_fea`（CalculiX 2.23 `C3D8I`）**：求解 **20.993 s**（70 步收敛），峰值载荷 **21.7875 kN**（`UTS = 435.75 MPa`，截断真应变 `0.8000`），NECK 预警 `t_necking_start = 11.133 s`（精准锚定 `first_event_s = 11.2 s`），`F434/F435` 断裂分离；600 帧 MP4 与同步核验片通过 `ffprobe` 与目视核查。

## 重点审查与已知轻度视觉细节披露

- **涉及范围**：删除旧 `pipeline/{assets,engines,export,gates,schema,run_batch.py}` 与 3 个老单测、淘汰 `slip_contact.py`/`laminate_tows.py` 手写求解器；重构 `pipeline/{spec,solvers,timeline,post_fracture,studio,render,verify,presets,cli.py}`、更新 `.github/workflows/pr-checks.yml`、`docs/composable-virtual-video-architecture.md`、`pipeline/README.md`、`tests/test_composable_pipeline.py` 与本变更单；`generator/`、`datasets/`、`review/` 零改动。
- **已知轻度视觉打磨项（非阻塞，后续视觉调优可调参改进）**：
  - `t1b_anom_cfrp_delam` 断后 `coasting_disp_mm = 2.8 mm` 开口相对紧凑，远景视角下上下参差断茬间距较小（特写中清晰可见无穿模）；
  - `t1a_metal_ductile_fea` 颈缩区特写可见轻微网格平直分面感，后续可在 Blender 渲染层补充平滑着色（`shade_smooth`）。

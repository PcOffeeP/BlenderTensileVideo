# 四层解耦虚拟拉伸视频与物理曲线架构规范

> **状态**：已按正式的**双真物理求解器架构（CalculiX 2.23 + OpenCourant ARM64）**完成全部物理求解闭环并淘汰所有手写近似物理求解器（`slip_contact.py` / `laminate_tows.py` 与旧 `pipeline/` 6 个遗留目录及 3 个老单测已全部删除；既有 `generator/` 保持只读）。

---

## 1. 核心架构原则（4 条硬约束）

1. **物理原因与导演拍摄彻底解耦（`ExperimentSpec` vs `ProductionSpec`）**：
   - **`ExperimentSpec`（纯物理因）**：只包含材料本构、试样几何、夹持边界力学与破坏物理规则（碳纤分层进度用无量纲 `trigger_progress ∈ (0, 1)`，**严禁写入任何视频秒数、相机/背景或求解器工具配置**）。
   - **`ProductionSpec`（纯导演与工具）**：包含时间编排 `TimelinePlan`（总时长、起载/起裂/全断秒数、帧率）、场景拍摄 `StudioCameraSpec`（机架、夹具、背景、灯光、自然 PBR 材质、相机、画质）与数值求解配置 `SolverConfig`（`backend`、网格、超时、`KE/IE ≤ 5%` 门禁、锁定镜像 digest 与 `mpi_ranks ∈ [1, 8]`）。
   - 64 项参数（`A1–J8`）通过 `PARAMETER_64_MAP` 1-to-1 映射到 `SampleSpec`，`D2–D6`（`MeasuredDeformation`）由求解器实算回填，严禁输入手填。

2. **双真物理求解器分工（零手写近似力学模型）**：
   - `pipeline/solvers/` 下仅保留两个工业级真物理插件（`SOLVER_REGISTRY = {"calculix", "opencourant"}`），统一实现位移域协议 `PhysicsSolver.solve(spec, out_dir) -> PhysicalTrajectory`：
     - **`calculix`（本机 CalculiX 2.23 `C3D8I` 隐式非线性有限元）**：负责慢速大变形连续体（金属延性颈缩、高分子等），保留防沙漏、精确 `±L0/2` 标距插值、全周界多边形截面积分与 48 步二分断裂截断。
     - **`opencourant`（OrbStack `linux/arm64` 原生容器显式有限元）**：锁定实测镜像 `docker.io/opencourant/opencourant:latest`（Digest `sha256:b3f042fe55bd856476bd1acc8ba9c55faa3f964e9d53b53eba3b3c7de5e4e874`，`2026-10-11`），统一 `kg, mm, ms`（对应 `kN, GPa, J`）单位制，执行容器内 `starter → mpirun engine_ompi → th_to_csv_linuxa64 / anim_to_vtk_linuxa64`：
       - **未夹紧夹口粘滑拉脱（A11）**：原生 `/SURF/PART/EXT` + `/INTER/TYPE7`（`Ifric=4` 静动衰减 + `Iform=1` 粘性摩擦），强制使用 `/DT/NODA/CST/0` + `/DT/INTER/CST/0`（**严禁与 `/DT/AMS` 混用**），对 `/TH/INTER/1` 切向 Z 冲量求导 `-d(impulse_z)/dt` 还原瞬时拉力并精准捕获脱夹归零点。
       - **碳纤 4 铺层 + 3 内聚力胶层分层崩断（A07）**：原生 `/PROP/SOLID` + `/MAT/ELAST` + `/FAIL/TENSSTRAIN` 铺层搭配 `/PROP/CONNECT`（`TYPE43`）+ `/MAT/LAW59`（`CONNECT`）+ `/FAIL/CONNECT`（`IFAIL_SO=1` 删胶层单元），配合 `/AMS` + `/DT/AMS/0`，通过 `d(EXTERNAL WORK)/du` 还原瞬时拉力，强制核验断前加载段 `KE/IE ≤ 5%` 并解析 VTK `EROSION_STATUS` 真实删单元数。
     - **容器与 MPI 运维守卫**：Docker 探测自动兜底 `/Applications/OrbStack.app/Contents/MacOS/xbin/docker` 与 `~/.orbstack/run/docker.sock`（避开悬空 `/usr/local/bin/docker` 软链）；`mpi_ranks` 硬限制 `<= 8`（默认 `4`）且多样本顺序执行防 Apple Silicon 自旋锁争抢。

3. **保留全部场景资产，机械禁止“物理不变只换背景”**：
   - 保留机架、夹具、背景与自然 PBR 材质资产；废除“Track 2 复用 Track 1A 物理轨迹换皮”。
   - `validate_batch_diversity()` 按 `experiment_physics_fingerprint(ExperimentSpec)` 机械拦截训练池同物理重复样本；扩批须同步改变物理参数并搭配 `randomize_studio_for_sample(seed, pool)` 随机化场景。

4. **严格单向依赖（`render/` 与 `post_fracture/` 零反向导入 `solvers/`）**：
   - `pipeline/timeline/` 将纯位移域 `PhysicalTrajectory` 编排为标准 `RenderTrajectory`（13 列 `.csv` + 完整逐帧运动学 `_field.npz` + `_meta.json` + 4 合 1 体检图）。
   - `pipeline/render/` 按 `driver_mode`（`field_3d` / `rigid_slide` / `multi_tow_rigid`）纯数据驱动网格与通用 Bullet 刚体引擎 `pipeline/post_fracture/`，由 AST 单测机械守卫零反向导入 `pipeline.solvers`。

---

## 2. 四层目录结构

```text
pipeline/
├── __init__.py / __main__.py / cli.py  # 统一惰性导出与分阶段 CLI
├── spec/            # [Layer 1] definitions.py (ExperimentSpec/ProductionSpec/64项映射), geometry.py, validator.py
├── solvers/         # [Layer 2] base.py (位移域 PhysicalTrajectory), calculix.py (CCX 2.23), opencourant.py (OrbStack ARM64 容器)
├── timeline/        # [Layer 3A] scheduler.py (位移域 -> 逐帧 RenderTrajectory 编排与 4 合 1 体检图)
├── post_fracture/   # [Layer 3B] energy_budget.py (通用 ShardSpec 与弹性能守恒), bullet_engine.py (通用 Bullet 烘焙), cfrp_bristle.py
├── studio/          # [Layer 4A] builder.py (Train/Val 物理互斥机架、夹具、灯光与自然 PBR 材质)
├── render/          # [Layer 4B] mesh_ops.py, actors.py (按 driver_mode 分发), runner.py (无头 Blender 5.2.1 入口)
├── verify/          # [Layer 4C] audit.py (曲线守恒/ffprobe/Bullet 遥测/DEC-009 时间轴), sync_composer.py (1600x720 动态红点对比片)
└── presets/         # 双域 JSON 原子预设 (material_specimen/apparatus_clamp/failure_rule + timeline/studio/solver) 与 compositions/
```

---

## 3. 分阶段标准调用

```bash
python3 -m pipeline presets
python3 -m pipeline audit

# 阶段 1：位移域真物理求解 + 导演时间编排（--physical-only 可仅落盘位移域物理包）
python3 -m pipeline solve --composition t1a_metal_ductile_fea --out-dir _work/modular-pipeline
python3 -m pipeline solve --composition t1b_anom_unclamped_slip --out-dir _work/modular-pipeline
python3 -m pipeline solve --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline

# 阶段 1B：零重算物理，直接按新时间轴重排视频帧数与起断时刻（后续 render/sync-video 传同一 --overrides）
python3 -m pipeline schedule --composition t1b_anom_cfrp_delam \
  --overrides '{"production":{"timeline":{"duration_s":25.0,"final_separation_s":18.0,"post_observe_s":7.0}}}' \
  --out-dir _work/modular-pipeline

# 阶段 2 & 3：无头 Blender 5.2.1 渲染完整 MP4 与 1600x720 同步动态红点曲线核验片
python3 -m pipeline render --composition t1b_anom_cfrp_delam \
  --overrides '{"production":{"timeline":{"duration_s":25.0,"final_separation_s":18.0,"post_observe_s":7.0}}}' \
  --out-dir _work/modular-pipeline --video
python3 -m pipeline sync-video --composition t1b_anom_cfrp_delam \
  --overrides '{"production":{"timeline":{"duration_s":25.0,"final_separation_s":18.0,"post_observe_s":7.0}}}' \
  --out-dir _work/modular-pipeline
```

# 四层解耦虚拟拉伸视频与物理曲线架构规范

> **状态**：已按 2026-12-16 架构重构对齐定案落地至 `pipeline/`（旧 Phase 1/2 遗留目录 `assets/ engines/ export/ gates/ schema/ run_batch.py` 及 3 个老单测已彻底退休删除；既有 `generator/` 保持只读）。

---

## 1. 核心架构原则（4 条硬约束）

1. **物理原因与导演拍摄彻底解耦（`ExperimentSpec` vs `ProductionSpec`）**：
   - **`ExperimentSpec`（纯物理因）**：只包含材料本构、试样几何、夹持边界力学与破坏物理规则（分层触发采用无量纲物理加载进度 `trigger_progress ∈ (0, 1)`，**严禁写入任何视频秒数、相机/背景或求解器网格设置**）。
   - **`ProductionSpec`（纯导演与工具）**：包含时间编排 `TimelinePlan`（视频总时长、起载/起裂/全断秒数、帧率）、场景拍摄 `StudioCameraSpec`（机架、夹具、背景、灯光、自然 PBR 材质、相机、画质）与数值求解配置 `SolverConfig`（后端插件、网格、超时、准静态动能比上限）。
   - 64 项参数（`A1–J8`）通过 `PARAMETER_64_MAP` 1-to-1 映射到 `SampleSpec`，`D2–D6`（`MeasuredDeformation`）由求解器计算后回填，严禁在输入配方中手填。

2. **统一可插拔位移域求解器（支持 OpenCourant 探针无缝切换）**：
   - `pipeline/solvers/` 下所有插件统一实现 `PhysicsSolver.solve(spec, out_dir) -> PhysicalTrajectory`（纯位移域 `crosshead_disp_mm`，零视频秒数依赖）。
   - 已内置 `calculix`（CalculiX 2.23 `C3D8I` 防沙漏三维有限元）、标准 `opencourant` 显式有限元插件契约（对接 `docker.io/opencourant/opencourant` ARM64 镜像，内置前置容器健康探针、超时熔断与 `KE/IE ≤ 5%` 准静态能量门禁），以及两个从旧大杂烩拆分出的独立过渡插件 `slip_contact_legacy`（A11 夹口粘滑）与 `laminate_tows_legacy`（A07 复材多束分层）。
   - 待独立侧对话完成 OpenCourant ARM64 镜像实测后，可按实测数据决定直接切全 OpenCourant（方案 C）或保留 `CalculiX + OpenCourant` 双插件（方案 B），上层 `timeline / post_fracture / studio / render / verify` 零改动。

3. **保留全部场景资产，但机械禁止“物理不动、只换皮背景”的重复扩批**：
   - 保留机架、夹具、背景与自然 PBR 材质资产；但彻底废除“Track 2 复用 Track 1A 同一物理变形场底座只换背景/时长”的换皮做法。
   - `validate_batch_diversity()` 按 `experiment_physics_fingerprint(ExperimentSpec)` 在训练池内机械拦截物理完全相同的重复样本；扩批须同步改变物理参数，并配合 `randomize_studio_for_sample(seed, pool)` 让背景、机架、夹具、光照与相机视角在各自 Train/Val 互斥池内随之随机变动。

4. **严格单向依赖（`render/` 零反向导入 `solvers/`）**：
   - 导演编排层 `pipeline/timeline/` 将纯位移域 `PhysicalTrajectory` 按 `TimelinePlan` 采样为标准 `RenderTrajectory`（13 列 `.csv` + 完整逐帧运动学 `_field.npz` + `_meta.json` + 4 合 1 体检图）。
   - 渲染层 `pipeline/render/` 按通用 `driver_mode`（`field_3d` / `rigid_slide` / `multi_tow_rigid`）纯数据驱动网格与通用 Bullet 刚体引擎 `pipeline/post_fracture/`，由 AST 单元测试机械断言 `render/` 与 `post_fracture/` 严禁 `import pipeline.solvers`。

---

## 2. 四层目录结构

```text
pipeline/
├── __init__.py / __main__.py / cli.py  # 统一惰性导出与分阶段 CLI
├── spec/            # [Layer 1] definitions.py (ExperimentSpec/ProductionSpec/64项映射), geometry.py, validator.py (物理/隔离/防换皮/场景随机化)
├── solvers/         # [Layer 2] base.py (位移域 PhysicalTrajectory), calculix.py, opencourant.py, slip_contact.py, laminate_tows.py
├── timeline/        # [Layer 3A] scheduler.py (位移域 -> 逐帧 RenderTrajectory 编排与 4 合 1 体检图)
├── post_fracture/   # [Layer 3B] energy_budget.py (通用 ShardSpec 与弹性能守恒), bullet_engine.py (通用 Bullet 烘焙), cfrp_bristle.py (可插拔几何)
├── studio/          # [Layer 4A] builder.py (Train/Val 物理互斥机架、夹具、灯光与自然 PBR 材质)
├── render/          # [Layer 4B] mesh_ops.py, actors.py (按 driver_mode 分发), runner.py (无头 Blender 5.2.1 入口)
├── verify/          # [Layer 4C] audit.py (曲线守恒/ffprobe/Bullet 遥测/DEC-009 时间轴), sync_composer.py (1600x720 同步红点对比片)
└── presets/         # 双域 JSON 原子预设 (material_specimen/apparatus_clamp/failure_rule + timeline/studio/solver) 与 compositions/
```

---

## 3. 分阶段标准调用

```bash
# 查看双域原子预设与组合配方
python3 -m pipeline presets

# 静态审计：64项映射、Train/Val 互斥池与防换皮批产多样性
python3 -m pipeline audit

# 阶段 1：位移域物理求解 + 导演时间编排（--physical-only 可仅落盘位移域物理包）
python3 -m pipeline solve --composition t1a_metal_ductile_fea --out-dir _work/modular-pipeline

# 阶段 1B：不重算物理，直接按新时间轴重排帧数与起断秒数
python3 -m pipeline schedule --composition t1a_metal_ductile_fea \
  --overrides '{"production":{"timeline":{"duration_s":25.0,"final_separation_s":18.0,"post_observe_s":7.0}}}' \
  --out-dir _work/modular-pipeline

# 阶段 2：无头 Blender 5.2.1 纯数据驱动渲染（追加 --video 编码 H.264 MP4）
python3 -m pipeline render --composition t1a_metal_ductile_fea --out-dir _work/modular-pipeline --video

# 阶段 3：合成 1600x720 左右实时动态红点曲线核验片并跑全项门禁
python3 -m pipeline sync-video --composition t1a_metal_ductile_fea --out-dir _work/modular-pipeline
```

# `pipeline/` 可组合虚拟拉伸视频与物理曲线生成包

完整架构与 10 类 64 项参数（`A1–J8`）正交拆解规范见 [composable-virtual-video-architecture.md](../docs/composable-virtual-video-architecture.md)。

## 1. 模块组成

- **`pipeline/blocks/`**：5 大正交配置积木（`MaterialSpecimenBlock`、`ApparatusClampBlock`、`LoadingTimelineBlock`、`FailurePostBlock`、`StudioCameraImagingBlock`）完整映射 64 项参数 `A1–J8`，并在 `validator.py` 中机械拦截 `1A/1B` 手填 `D2–D6`、高刚度材料柔性弯曲/正弦摇摆、超能量预算碎块及 Train/Val 跨池资产混用。
- **`pipeline/presets/`**：原子 JSON 积木预设库与标杆组合配方，支持按 ID 自由拼装与局部字段覆写，彻底消除按示例单独写脚本。
- **`pipeline/solvers/` & `pipeline/trajectories/`**：双物理求解后端（CalculiX 2.23 三维 `C3D8I` 非线性有限元后端 + 库仑接触粘滑/层合多束渐进损伤后端），统一输出标准 `TrajectoryPackage`（13 列有量纲 `.csv` + `_field.npz` + `_meta.json` + 4 合 1 体检图），并支持 Track 2 免跑 FEA 直接按时间轴重映射复用。
- **`pipeline/fracture_rb/`**：可释放弹性应变能预算器、断前刚性直楔分层、1 帧硬直静止残茬与 Blender 5.2.1 Bullet 刚体碎丝/碎块烘焙器。
- **`pipeline/studios/` & `pipeline/renderer/`**：训练池（`1A + Track 2`）与异常验证池（`1B`）物理互斥的试验机架、夹具、自然 PBR 材质、无头渲染器、`1600×720` 左右实时动态曲线合成器与 `ffprobe` 解码时间戳核验器。

> 注：仓库早期 Phase 1/2 静态预检入口（`pipeline/run_batch.py` 及 `pipeline/gates/anti_leakage.py`）暂保留兼容以通过既有历史回归单测，新样本与后续扩展统一走下述 `python3 -m pipeline` / `from pipeline import ...` 可组合入口。

## 2. 分阶段 CLI 用法

```bash
# 查看所有可用原子积木预设与组合配方
python3 -m pipeline presets

# 静态审计 64 项参数覆盖、Train/Val 资产池互斥与全部预设配方合法性
python3 -m pipeline audit

# 阶段 1：仅求解物理曲线与三维变形轨迹包（秒级完成，无需启动 Blender）
python3 -m pipeline solve --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline

# 阶段 2：在无头 Blender 5.2.1 中烘焙 Bullet 刚体并渲染快检图（追加 --video 渲染完整 H.264 MP4）
python3 -m pipeline render --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline --video

# 阶段 3：合成 1600x720 左纯净画面 + 右实时红点曲线核验片并执行物理/时间戳全检
python3 -m pipeline sync-video --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline
```

## 3. Python 组合调用示例

```python
from pathlib import Path
from pipeline import compose_sample, solve_trajectory, render_sample

spec = compose_sample(
    sample_id="t1b_custom_cfrp",
    title_zh="自定义碳纤刚性崩断样本",
    track="1B",
    archetype="A07",
    seed=900000123,
    material_specimen="t700_cfrp_laminate_20tow",
    apparatus_clamp="val_portal_hydraulic_clamped",
    loading_timeline="t1b_cfrp_delam_burst_20s",
    failure_post="cfrp_rigid_wedge_bullet_burst",
    studio_camera_imaging="val_eevee_optical_lab_front",
    overrides={"material_specimen": {"failure_eng_strain": 0.0122}},
)
pkg = solve_trajectory(spec, Path("_work/modular-pipeline"))
render_sample(spec, pkg, Path("_work/modular-pipeline"), render_video=True)
```

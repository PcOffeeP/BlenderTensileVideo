# `pipeline/` 四层解耦虚拟拉伸视频与物理曲线包

完整架构设计与约束规范见 [composable-virtual-video-architecture.md](../docs/composable-virtual-video-architecture.md)。

## 1. 四层职责划分

- **Layer 1 · `pipeline/spec/`**：把配方彻底切分为 **物理实验输入 `ExperimentSpec`**（材料、几何、夹持力学、无秒数破坏规则）与 **导演拍摄配置 `ProductionSpec`**（时间轴、场景/相机/画质、求解器配置），完整映射 64 项参数 `A1–J8`，并在 `validator.py` 中机械守卫物理红线、Train/Val 资产池互斥与**禁止“物理不变只换背景”**的批产多样性校验。
- **Layer 2 · `pipeline/solvers/`**：统一可插拔位移域物理求解层（零视频秒数），内置 `calculix`（CCX 2.23 `C3D8I` 有限元）、`opencourant`（Docker ARM64 显式有限元插件契约与 `KE/IE ≤ 5%` 能量门禁），以及独立拆出的过渡求解器 `slip_contact_legacy`（A11 打滑）与 `laminate_tows_legacy`（A07 复材分层），统一输出同构 `PhysicalTrajectory`。
- **Layer 3 · `pipeline/timeline/` & `pipeline/post_fracture/`**：`timeline` 将纯位移域物理历程独立编排到目标视频时长/帧率/起断秒数，输出标准 `RenderTrajectory`（13 列 `.csv` + 完整逐帧状态 `_field.npz` + `_meta.json` + 4 合 1 体检图）；`post_fracture` 提供通用弹性能守恒预算、通用 Blender Bullet 刚体烘焙引擎（消费通用 `ShardSpec`）与可插拔碎裂几何插件。
- **Layer 4 · `pipeline/studio/`、`pipeline/render/`、`pipeline/verify/`**：`studio` 保留全部 Train/Val 互斥机架/夹具/背景/自然 PBR 资产并支持随物理参数同步随机化；`render` 按通用 `driver_mode` 纯数据驱动渲染（AST 单测保证严禁反向导入 `solvers/`）；`verify` 负责物理守恒、`ffprobe` 时间戳、Bullet 遥测、DEC-009 时间轴与 1600×720 左右动态红点对比片核验。

## 2. 分阶段 CLI 用法

```bash
python3 -m pipeline presets
python3 -m pipeline audit
python3 -m pipeline solve --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline
python3 -m pipeline schedule --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline
python3 -m pipeline render --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline --video
python3 -m pipeline sync-video --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline
```

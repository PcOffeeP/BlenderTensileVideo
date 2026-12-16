# `pipeline/` 四层解耦虚拟拉伸视频与物理曲线包（方案 B：CalculiX + OpenCourant）

完整架构设计与实测规范见 [composable-virtual-video-architecture.md](../docs/composable-virtual-video-architecture.md)。

## 1. 四层职责与方案 B 双物理底座

- **Layer 1 · `pipeline/spec/`**：把配方切分为 **物理实验输入 `ExperimentSpec`**（材料、几何、夹持力学、无秒数破坏规则）与 **导演工具配置 `ProductionSpec`**（时间轴、场景/相机/画质、求解器），完整映射 64 项参数 `A1–J8`，机械守卫物理红线、Train/Val 资产池互斥与**禁止“物理不变只换背景”**的批产多样性校验。
- **Layer 2 · `pipeline/solvers/`（零手写近似力学模型）**：仅注册两个工业级真物理插件，统一输出纯位移域 `PhysicalTrajectory`：
  - `calculix`：本机 CalculiX 2.23 `C3D8I` 隐式三维有限元（慢速大变形连续体，如金属颈缩）；
  - `opencourant`：OrbStack ARM64 容器显式有限元（`docker.io/opencourant/opencourant:latest`，Digest `sha256:b3f042fe55bd856476bd1acc8ba9c55faa3f964e9d53b53eba3b3c7de5e4e874`），原生求解未夹紧库仑粘滑拉脱（`/INTER/TYPE7 Ifric=4` + `/DT/NODA/CST`）与 4 层碳纤内聚力分层崩断（`/PROP/CONNECT` + `/MAT/LAW59` + `/FAIL/CONNECT` + `/DT/AMS`，断前 `KE/IE ≤ 5%` 门禁）。
- **Layer 3 · `pipeline/timeline/` & `pipeline/post_fracture/`**：`timeline` 独立将位移域物理历程编排为标准 `RenderTrajectory`（13 列 `.csv` + 完整逐帧状态 `_field.npz` + `_meta.json` + 4 合 1 体检图）；`post_fracture` 提供通用弹性能预算、通用 Blender Bullet 刚体烘焙引擎（`ShardSpec`）与可插拔碎裂几何。
- **Layer 4 · `pipeline/studio/`、`pipeline/render/`、`pipeline/verify/`**：`studio` 保留全部 Train/Val 互斥机架/夹具/背景/自然 PBR 资产并支持随物理参数同步随机化；`render` 按 `driver_mode` 纯数据驱动渲染（AST 单测守卫零反向导入 `solvers/`）；`verify` 负责曲线守恒、`ffprobe` 时间戳、Bullet 遥测、DEC-009 时间轴与 1600×720 左右动态红点对比片核验。

## 2. 分阶段 CLI 用法

```bash
python3 -m pipeline presets
python3 -m pipeline audit
python3 -m pipeline solve --composition t1a_metal_ductile_fea --out-dir _work/modular-pipeline
python3 -m pipeline solve --composition t1b_anom_unclamped_slip --out-dir _work/modular-pipeline
python3 -m pipeline solve --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline
python3 -m pipeline render --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline --video
python3 -m pipeline sync-video --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline
```

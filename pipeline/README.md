# `pipeline/` 四层解耦虚拟拉伸视频与物理曲线包（CalculiX + OpenCourant）

完整架构设计与实测规范见 [composable-virtual-video-architecture.md](../docs/composable-virtual-video-architecture.md)。

## 1. 四层职责与双真物理底座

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

## 3. A11 未夹紧试制

`experiment.apparatus_clamp.slip_mode` 仅区分制作方式，两条新配方都使用未夹紧、试样未断裂的原标签。原配方省略此字段时仍走 `natural`，沿用持续夹压下的滑出路径。

| 组合 | 模式 | 夹持边界与时间编排 |
|---|---|---|
| `t1b_a11_gradual` | `gradual_release` | 上夹口行程达到埋入长度的 72.5% 后开始松夹，起滑到片尾的剩余帧中约 74% 留给渐进段 |
| `t1b_a11_sudden` | `sudden_release` | 行程达到埋入长度的 3.6% 后开始松夹，首例在 F241 达到卸载前峰值，F242 归零，F305 顶端退出，F329 停住 |

两条首例使用 Q235B 平板和 16 mm 夹持长度，机架刚度取 400 kN/mm。释放位置是建模假设。OpenCourant 在 0.5 ms 内撤去夹紧位移，每 0.05 ms 记录一次接触冲量和节点位移。解析时校验载荷、瞬脱前微滑和端部退出顺序，保留原有能量上限、横梁单调性和机架柔度检查。动态求解采用质量缩放和阻尼，载荷与回缩只用于检查合成动作，不能用于辨识真实夹具的临界载荷或回弹速度。

在仓库根目录依次执行下列命令，输出目录应使用任务独占路径。

```bash
out=_work/a11-reproduction
for id in t1b_a11_gradual t1b_a11_sudden; do
    python3 -m pipeline solve --composition "$id" --out-dir "$out" &&
    python3 -m pipeline render --composition "$id" --out-dir "$out" --video &&
    python3 -m pipeline sync-video --composition "$id" --out-dir "$out" || break
done
```

时间轴从 0 开始。查看 `curves/<id>_meta.json` 中的 `slip_onset_frame`（相对位移持续达到 0.05 mm）、`unload_frame`（切向载荷持续归零）和 `pullout_frame`（试样顶端越过夹口）。两条配方都按 D1「分阶段变化」、F1「短续行自动停机」记录，退出后续行 2.93 mm。渐进例归零后第 3 帧已退出，再续行 8 帧。瞬脱例保留一帧卸载和端部回缩，沿已求解的位移轴匀速行进至顶端首次越界，随后用 0.8 s（24 帧）匀减速停住。为避免镜头内夹具跳动，瞬脱例按视频时间将夹具速度限制在 12 mm/s 以内（30 fps 下每帧最多 0.4 mm）。瞬脱例的 `rendered_max_crosshead_disp_mm` 取成片 CSV 峰值，`max_crosshead_disp_mm` 保留求解器完整行程，后者含停机后未采用的部分。所有通道共同重排，帧间速度仅代表演示节奏。夹口唇部和顶端使用各自相对夹紧结束时的节点位移，咬痕带随两点间的材料段运动。导出时间轴只用起滑帧的解码时间戳填写 `unclamped_start_sec`，不填断裂帧。

# 可组合虚拟拉伸视频生成架构与 10 类 64 项约束规范

> **状态**：已对齐 `/grill-me` 八项架构定案（2026-12-15），作为 `pipeline/` 可组合 Python 包的正式设计基准。既有 `generator/` 保持只读；`pipeline/` 早期 Phase 1/2 静态预检模块在 Milestone 2 完成全模板迁移前保持兼容冻结。

---

## 1. 设计目标与三轨职责边界

下游视觉流式分类与评测主线（`TensileAgent-Finetune` 四头 `tensile-jev-4head/1`）**在训练和评测时均只输入视频，不输入拉伸曲线**。本仓库生成的物理拉伸曲线（载荷-位移、工程应力-应变、真应力-真应变、局部截面比等）统一承担**上游前置物理质检凭证**职责——证明虚拟画面中的滑移、伸长、收腰、分层与崩断严格服从真实拉伸力学规律，杜绝“手写动画瞎编运动节奏”。

| 轨道 | 用途与禁训边界 | 物理曲线与变形场来源 | 渲染引擎与防泄漏池 |
|---|---|---|---|
| **Track 1A（物理验真训练标杆）** | 经物理曲线前置验真后，**仅视频进入训练集**；重点覆盖运动节奏易失真的核心机制（未夹紧 vs 正常夹持对照、金属延性颈缩、复材分层刚性崩断、局部开裂、爆炸性断裂） | 由双物理求解器实算输出标准 `TrajectoryPackage`（并沉淀为可复用变形场底座库） | `BLENDER_EEVEE` PBR（自然材质色）；绑定 **Train 资产/机位/种子池** |
| **Track 1B（物理验真异常验证集）** | **永久禁训**；面向全部异常现象与难负例构造同材料同外观反事实配对，经物理曲线前置验真后，**仅视频用于异常判别评测** | 由双物理求解器（或外部有量纲物理曲线 CSV 数值反演，严禁窥探内部状态位）生成 `TrajectoryPackage` | `BLENDER_EEVEE` PBR（自然材质色）；独占 **Val 资产/机位/种子池** |
| **Track 2（大规模纯视觉训练增广）** | **进入训练集**；量大管饱，覆盖多样时长、机架、夹具、机位、光照与成像退化 | **免重复跑重有限元**：直接加载并按时间轴重映射 Track 1A 已验真入库的 `TrajectoryPackage` 变形场底座 | 配置可切换（轻量 `BLENDER_EEVEE` 或高速 `BLENDER_WORKBENCH`）；绑定 **Train 资产/机位/种子池** |

---

## 2. 10 类 64 项参数（`A1–J8`）的正交五积木拆解

彻底废除按样本名写死 `if/elif` 的单脚本写法，将 [video-generation-parameters.md](video-generation-parameters.md) 的 10 类 64 项参数正交拆分为 **5 块独立可复用的配置积木**（存放在 `pipeline/blocks/` 与 `pipeline/presets/` 数据包中）：

| 积木模块 | 覆盖的 64 项参数编号 | 核心职责与物理自变量扩展 |
|---|---|---|
| **① `MaterialSpecimenBlock`（材料与试样积木）** | `A1–A4`（4 项）+ `B1–B7`（7 项）= **11 项** | 定义材料大类、牌号、内部结构（均质/层合/编织/纤维束）、纤维方向、试样外形与截面尺寸（毫米真值），并携带本构自变量：弹性模量 $E$、泊松比 $\nu$、密度 $\rho$、屈服强度 $\sigma_y$、Swift 硬化指数 $(n, \varepsilon_0)$、失效应变或断裂真应变阈值 $\varepsilon_{f}$、初始微缺陷中心 $z_0$ 与幅值（决定颈缩发生位置，替代手填 `D6`）、以及复材铺层/纤维束划分 `(nx_tows, ny_tows)`。 |
| **② `ApparatusClampBlock`（装置与夹持积木）** | `C1–C6`（6 项）= **6 项** | 定义试验机机架结构、夹具型号、嵌入接触长度 $L_{\text{embed}}$、加载轴向、动静端模式与夹持状态（`正常` / `未夹紧`），并携带机架串联刚度 $K_m$（kN/mm）及库仑接触参数（法向夹持力 $N_{\text{clamp}}$、静/动摩擦系数 $\mu_s, \mu_k$、齿距特征长度）。 |
| **③ `LoadingTimelineBlock`（加载与时间轴积木）** | `D1`（1 项）+ `G1–G5`（5 项）+ 求解器回填 `D2–D6`（5 项）= **11 项** | 定义横梁位移驱动方式 `D1` 与视频时间锚点 `G1–G5`（总时长、起载时刻、首次起裂/滑移/分层时刻、贯通分离时刻、断后观察时长）。**硬红线**：`1A / 1B` 配置中 `D2–D6`（标距伸长幅度、分布、颈缩深浅/宽度/位置）必须置为 `solver_derived`（禁止手填外形数字），统一由物理求解器根据积木 ①② 实算后回填到 `MeasuredDeformation`；`Track 2` 则引用 `basis_trajectory_id` 做时间轴伸缩复用。 |
| **④ `FailurePostBlock`（破坏与断后刚体积木）** | `E1–E11`（11 项）+ `F1–F4`（4 项）= **15 项** | 定义破坏结果、主机制、位置类别、起裂数、断口倾角与形貌、破坏发展帧数 `E8`、分层脱粘长度/开口/先后顺序及分层退化阶梯 `delam_stages`、停机续行规则 `F1`、自由碎屑数 `F2`、残段运动 `F3` 与刚体阻尼/释能转化上限 $\eta_{\text{ke,max}}$。 |
| **⑤ `StudioCameraImagingBlock`（场地、机位与画质积木）** | `H1–H6`（6 项）+ `I1–I7`（7 项）+ `J1–J8`（8 项）= **21 项** | 定义相机方位/俯仰/横滚/景别/偏移/透视焦距、渲染引擎与自然材质表面质感（拉丝金属、单向/编织碳纤、丝光高分子、哑光陶瓷等，**零假色滤镜**）、机架涂装与场地灯光、标距线/夹口咬痕标记，以及偶数分辨率（硬上限 $W \times H \le 865,000\text{ px}$）、帧率、Bullet 子步数、合成器失焦/遮挡与编码参数。 |

> **64 项完整性核验**：$11 + 6 + 11 + 15 + 21 = 64$ 项，`A1–J8` 每一项均有唯一归属字段，无遗漏、无双写。

---

## 3. 双物理求解器与统一 `TrajectoryPackage` 契约

无论底层由哪类物理求解器计算，`pipeline/solvers/` 均输出完全同构的 **`TrajectoryPackage`** 目录包（含 `<id>.csv` 13 列有量纲拉伸曲线、`<id>_field.npz` 三维变形/接触/铺层状态场、`<id>_meta.json` 溯源与实测 `D2–D6` 回填摘要、以及可选 `<id>_curve_4in1.png` 四合一体检图）：

1. **后端 1：`calculix_3d`（CalculiX 2.23 三维非线性有限元后端）**
   - 适用范围：全部连续体弹塑性大变形颈缩（金属圆棒/平板/狗骨）、超弹性或大应变高分子、陶瓷线弹性高储能、以及带预置缺口的局部开裂三维裂口张开位移场（COD）。
   - 机械精度守卫：强制采用 `C3D8I` 非协调六面体单元与 `*STEP, NLGEOM` 两步法求解；显式构造精确落在标距边界（如 $z = \pm 25.000000\text{ mm}$）的节点平面；用固定列宽 Fortran 切片解析 `.frd` 全场节点位移，用 `MIDBOUND` 全周界节点鞋带公式（Shoelace）积分真实变形截面积，并用 48 步二分求根精确截断于断裂真应变阈值 $\varepsilon_f$；断后下残段静止保留永久塑性形貌，上残段随上夹具刚性平移续行（净材料标距误差 $= 0.0000\text{ mm}$）。
2. **后端 2：`contact_laminate`（库仑接触粘滑与层合渐进损伤后端 + 纯 CSV 反演器）**
   - 适用范围：隐式静态有限元易发散的两类界面不连续机制——**未夹紧库仑粘滑滑出**与**复材层间分层 + 多纤维束渐进刚度折减**。
   - 机械精度守卫：
     - 未夹紧粘滑严格满足机架-试样串联柔度闭合 $\Delta L_{\text{crosshead}} = \Delta L_{\text{free}} + F / K_m + u_{\text{slip}}$，粘着段 $\Delta u_{\text{slip}} = 0$、突滑段 $\Delta u_{\text{slip}} > \Delta x$，并在剩余有效夹持长度 $L_{\text{rem}} = L_{\text{embed}} + \Delta L_{\text{free}} - \Delta L_{\text{crosshead}} \le 0$ 帧立即载荷归零；
     - 复材分层与多束断裂严格按共享纤维束面积分区追踪每次分层刚度折减与残余承载核芯面积比；
     - 在 Track 1B 曲线验证模式下，渲染器仅允许从 `<id>.csv` 的数值列（严禁读取 `curve_regime` 字符串或内部布尔位）反演滑移量、剩余接触长度、分层掉载帧和残余束面积。

---

## 4. 高刚度脆性/复材刚性崩坏与 Blender Bullet 刚体规则（根治柔性摆动）

针对弹性模量 $E \ge 50\text{ GPa}$（碳纤维复材、陶瓷、高刚度金属）或脆性/界面脱粘/爆炸机制，`pipeline/blocks/validator.py` 与 `pipeline/fracture_rb/` 强制执行以下四条物理硬约束：

1. **代码级禁止柔性弯曲与正弦摇摆**：
   - 当 $E \ge 50,000\text{ MPa}$ 或机制属于 `("脆性断裂", "界面脱粘", "爆炸性断裂")` 时，强制锁定 `allow_flexible_bending = False`、`post_oscillation_amp = 0.0`，任何弯曲幂函数或断后阻尼正弦摆动配置直接拒收。
2. **断前分层仅允许“刚性直楔微折角”（零曲线弓起）**：
   - 断前加载期主承载核芯全程弹性绷直；发生层间脱粘的外表铺层/边束仅允许绕脱粘根部 $z_{\text{root}}$ 以恒定小折角 $\theta_{\text{wedge}}$ 刚性直线楔开（位移关于轴向距离严格一阶线性，二阶曲率 $\partial^2 x / \partial z^2 \equiv 0$），彻底杜绝中部鼓肚或“灯笼状”柔性弯曲。
3. **崩断帧 1 帧瞬时刚性释放 + 夹持残段绝对静止硬直断茬**：
   - 每根达到断裂阈值的纤维束/脆性截面在 **1 帧内**（$\Delta f = 1$）瞬时释放弹性轴向伸长并分裂为上下两段独立刚性参差断茬（各束按确定性伪随机轴向错落分布 `stagger_mm` 形成真实毛刷/木刺状参差断口）；
   - 自断裂次帧起，下夹持残段相对于世界坐标系顶点速度恒为 `0.000000 mm/frame`，上夹持残段仅随上夹具刚性平移，**零回摆、零慢速卷曲**。
4. **脱落碎丝 / Voronoi 碎块由 Blender Bullet 刚体引擎实算**：
   - 脱落的刚性碳纤碎丝或 `bmesh.ops.bisect_plane` 凸多面体碎块在崩断帧前保持 `kinematic=True` 且隐藏，在精确崩断帧切换为 `ACTIVE`（`CONVEX_HULL`，`kinematic=False`），被赋予由断前可释放弹性应变能
     $$U_e = \frac{F_{\text{pre}}^2 \, L_{\text{eff}}}{2 \, E_{\text{eff}} \, A_0}$$
     约束的确定性初速度与角速度脉冲（强制校验总初始动能 $\sum KE_i \le \eta_{\text{ke,max}} U_e$，其中 $\eta_{\text{ke,max}} \le 0.35$）；
   - 在真实重力场（$g = 9.81\text{ m/s}^2$，对应场景尺度 `1 BU = 100 mm` 下 `-98.1 BU/s²`）中与 `PASSIVE` 下夹具及带唇边接料托盘发生刚体碰撞并自然落定，逐帧世界变换烘焙至内存回放并落盘 `bullet_telemetry.json` 供自动化守恒单测核验。

---

## 5. 训练池（`1A + Track 2`）与异常验证池（`1B`）的结构化防泄漏隔离

取消把金属染成蓝紫色的 `CIELAB ΔE >= 15` 假色限制，**全面回归真实材料自然色与物理质感**，改由 `pipeline/blocks/validator.py` 在渲染前对 **训练池（`train`：Track 1A + Track 2）** 与 **验证池（`val`：Track 1B）** 强制校验五维物理互斥分池：

| 隔离维度 | 训练池（Track 1A + Track 2）允许空间 | 异常验证池（Track 1B，永久禁训）独占空间 |
|---|---|---|
| **样本 ID 与随机种子段** | `t1a_*` / `vtrain_*`；`seed ∈ [100_000_000, 799_999_999]` | `t1b_*` / `veval_*`；`seed ∈ [900_000_000, 999_999_999]` |
| **试验机机架（`C1` / `machine_asset_id`）** | `train_wide_slate_dual_col`（宽距浅石板灰双立柱工业机架）、`train_single_col_cantilever`（单柱悬臂台架） | `val_compact_charcoal_portal`（紧凑深炭灰门式精密试验机架，带专属接料托盘） |
| **夹具构型（`C2` / `grip_asset_id`）** | `train_flat_bolted_plate`（外露四螺栓平板压夹）、`train_clevis_pin_grip`（销轴连接夹头） | `val_hydraulic_serrated_wedge`（液压倒角楔形锯齿夹头） |
| **场地背景与布光（`I5` / `I6`）** | 冷灰工业墙 / 简化纯色板 + 正面柔光或侧逆轮廓光 | 暖石色光学实验台背景 + 专属三点实验室柔光箱 |
| **相机透视焦距与方位角区间（`H1` / `H6`）** | 正交，或透视焦距 `35–64 mm` / `95–110 mm`，水平方位角 `azimuth_deg ∈ [+8°, +28°]` 或 `[-28°, -16°]` | 透视焦距独占 `68–78 mm`，水平方位角独占 `azimuth_deg ∈ [-14°, -6°]` |

---

## 6. `pipeline/` 可组合 Python 包分层结构与调用方式

```text
pipeline/
├── __init__.py          # Python 组合调用入口: load_block_preset, compose_sample, validate_sample, solve_trajectory, render_sample
├── __main__.py          # CLI 入口: python3 -m pipeline {presets,compose,solve,render,sync-video,audit}
├── cli.py               # 分阶段命令行调度（solve 无需启动 Blender；render 驱动无头 Blender 5.2.1）
├── blocks/              # [模块 1] 5 大正交积木 dataclass (覆盖 A1-J8) 与跨积木物理/防泄漏硬校验器
├── presets/             # [数据包] 原子 JSON 积木预设库与标杆组合配方（material_specimen / apparatus_clamp / ...）
├── trajectories/        # [模块 2] 统一 TrajectoryPackage 读写、4 合 1 曲线体检图绘制与 Track 2 时间重映射
├── solvers/             # [模块 3] CalculiX 3D FEA 后端与库仑接触/层合渐进损伤后端（含纯 CSV 数值反演器）
├── fracture_rb/         # [模块 4] 弹性能预算计算器、刚性直楔分层、1 帧硬直残茬与 Bullet 刚体碎丝/碎块烘焙器
├── studios/             # [模块 5] Train / Val 物理互斥试验机架、夹具、自然 PBR 材质与固定相机灯光装配器
└── renderer/            # [模块 6] 无头 Blender 配方渲染器、1600×720 左右实时联动合成器与物理/时间戳验收器
```

### 两种标准调用范式（零单样本脚本）

1. **分阶段命令行拼装调用**（只算曲线时秒级完成、完全不启动 Blender）：
   ```bash
   # 仅通过 5 块积木预设（支持覆写任意物理自变量）求解物理曲线与三维变形轨迹包 + 4合1曲线体检图
   python3 -m pipeline solve --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline

   # 读取已生成的轨迹包，在无头 Blender 5.2.1 中烘焙 Bullet 刚体并渲染快检图或完整 MP4
   python3 -m pipeline render --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline --video

   # 合成 1600x720 左纯净画面 + 右实时动态红点曲线核验片并跑全项物理/时间戳门禁
   python3 -m pipeline sync-video --composition t1b_anom_cfrp_delam --out-dir _work/modular-pipeline
   ```
2. **Python 模块 `import` 自由组合调用**：
   ```python
   from pathlib import Path
   from pipeline import compose_sample, solve_trajectory, render_sample

   spec = compose_sample(
       sample_id="t1b_custom_cfrp_fast_burst",
       title_zh="自定义碳纤刚性崩断样本",
       track="1B",
       archetype="A07",
       seed=900000123,
       material_specimen="t700_cfrp_laminate_20tow",
       apparatus_clamp="val_portal_hydraulic_clamped",
       loading_timeline="t1b_cfrp_delam_burst_20s",
       failure_post="cfrp_rigid_wedge_bullet_burst",
       studio_camera_imaging="val_eevee_optical_lab_front",
       overrides={"material_specimen": {"failure_eng_strain": 0.0125}},
   )
   pkg = solve_trajectory(spec, Path("_work/modular-pipeline"))
   render_sample(spec, pkg, Path("_work/modular-pipeline"), render_video=True)
   ```

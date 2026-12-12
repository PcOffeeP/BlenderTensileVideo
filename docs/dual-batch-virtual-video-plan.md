# 双批虚拟拉伸视频统一参数化生成方案与实施蓝图（`eval-virtual-v1` + `train-aug-v1`）

> **文档定位**：面向后续实施（Codex / ChatGPT / 工程开发者）的完整工程规格与执行蓝图。基于本仓既有的 [10 类 64 项视频生成参数规范](video-generation-parameters.md)、[虚拟拉伸试验视频设计与制作流程](DESIGN.md) 与 [独立虚拟补充测评集设计方案](virtual-eval-v1-design-proposal-20261126.md)，给出**如何在 64 项参数基础上通过参数化架构系统性地改变整体拉伸视频的物理过程、画面表现与标签结果**，并分阶段交付两批严格隔离的虚拟视频数据集。
>
> **状态**：方案经双仓源码核对与两轮架构盲审定稿（2026-12-12），**尚未开始编码实施**；按第 8 节分阶段 PR 落地，历史既有资产全程只读不动。

---

## §1 任务目标、三域隔离红线与既有资产边界

### 1.1 两批目标虚拟视频规格总览

下游 `TensileAgent-Finetune` 当前以 **`Qwen3-VL-8B-Instruct`** 为首轮微调主基座（`DEC-008` 锁定 4-bit QLoRA，主用 `video/16f` 16 帧与 `images/8f` 8 帧无损预抽 PNG 通道），真实有效开发池共 87 源 / 1,299 片段（Fold 0 干净训练集 886 条），封存终测集 `eval-test-v1`（314 片 / 21 源）存在 **3 个 0 正例黑洞**（`爆炸性断裂`、`未夹紧`、`开裂`）与 **5 个 ≤3 源超稀疏类**（`界面分离`、`断后脱夹`、`夹持根部`、`标距外非根部`、`脆性断裂`）。

本方案在上游 `BlenderTensileVideo` 仓落地一套统一参数化框架 `pipeline/`，交付两批定位与视觉域完全隔离的数据集：

| 维度 | 批次 A：独立虚拟补充测评集（`datasets/eval-virtual-v1/`） | 批次 B：千条级训练增广集（`datasets/train-aug-v1/`） |
|---|---|---|
| **核心用途** | 补齐真实测试集 0 正例与超稀疏类的**独立并行诊断评测**，永久禁入任何 SFT 训练 | 为下游微调提供**大规模可控增广训练数据**（支持与真实 886 条按比例消融混采） |
| **源片规模与时长** | **30 条主源片**（锁定 **10–12 秒**，断裂锚点 `[4.5 s, 7.5 s]`）+ **6 条（3 组配对）`w_200_400` 物理 ROI 退化源片** = **36 条独立源片** | **1,080 条独立长源视频**（**10–18 秒**完整加载→破坏→断后过程） |
| **下游切片规模** | 经 `virtual.py --mode event-anchor` 切出 **~72–90 条 L2 切片** | 经下游新增 `--mode train-multiwindow` 切出 **3,200–3,800 条 L2 训练切片** |
| **渲染引擎（硬隔离）** | **100% 独占 Blender 5.2.1 `BLENDER_EEVEE` PBR** + 透视相机（60–75 mm）+ 实验室区域光 | **80%（~860 源）升级版 C/NumPy 多核 3D 光栅器** + **20%（~220 源）`BLENDER_WORKBENCH`（零 PBR/EEVEE）+ Bullet 刚体** |
| **采样形式** | **反事实锁参配对**：同组 `pair_id` 锁死外观/夹具/机位/灯光/时长/时刻，仅翻转目标物理机制 | **分层配额 + 约束 Sobol 准随机采样**：14 个模板族内覆盖几何/力学/视角/光学/三档画幅变化 |
| **命名空间与种子** | `veval_v1_<pair_id>_<variant>` / `veval_v1_lowres_*`；`seed ∈ [900_000_000, 999_999_999]` | `vtrain_v1_<arch>_<idx:04d>`；`seed ∈ [100_000_000, 499_999_999]` |
| **标签与质量验收** | 自动化物理/反捷径/防泄漏门禁 + **100% 人工逐片按 `docs/label.md` 重标 + 实际输入（8f/16f）可见性审计** | **14 族首例人工放行** → 逐帧遥测硬过滤 → **11 叶字段确定性切片标签派生** → **5%–10%（60–100 源）分层盲抽**（任一族错误率 `> 2%` 熔断返工） |

### 1.2 既有资产只读边界与本机生产约束

1. **既有资产零侵入**：以下既有目录与历史脚本全程只读不动，新代码统一落地于 `pipeline/`，新产物落地于新版本目录：
   - `generator/`（17 个 V1 历史脚本）
   - `datasets/video-V1/`（65 条已确认整片验证数据）
   - `review/visual-space-20261121/`（58 条训练扩充前驱样片，原样冻结留档）
   - `review/phase0-eval-comparison-20261126/`（6 条 EEVEE Phase 0 对照样片与逐字节 `audit_report.json`）
2. **本机实测硬件与磁盘治理**（2026-12-09 实测）：
   - 生产主机：Apple M4（10 核 CPU、24 GB 统一内存、可用磁盘 **203 GiB**），Blender 路径 `/Applications/Blender.app/Contents/MacOS/Blender`（**Blender 5.2.1 LTS**，内置 Python 3.13 + NumPy 2.3.4），已装 Clang、`ffmpeg`/`ffprobe`。
   - 体积与流式编码红线：`eval-virtual-v1`（36 源）预计 **35–60 MB**，`train-aug-v1`（1,080 源）预计 **1.2–2.0 GB**（所有 `*.mp4` 由 `.gitignore` 排除出 Git）。高速光栅器必须用 `ffmpeg stdin rawvideo` 管道流式直出（零临时 PNG）；Blender 管线必须逐条执行「渲染 → 门禁核验 → 编码 → 立即删除临时 PNG 帧（仅留 8f/16f 接触表与遥测摘要）」滚动清理，峰值临时盘占用 `< 2 GB`。
   - **Git 仓库瘦身边界**：`datasets/train-aug-v1/` 中入 Git 的仅含 `labels.csv`（1,080 行）、上游源清单 `manifest.json`、窗口级遥测与派生标签清单 `telemetry_summary.jsonl`（1,080 行约 1.5–2.0 MB，含每源关键度量与每个预规划切片窗口的起止帧、采样帧校验与独立 11 叶字段标签）与配置索引 `metadata_index.jsonl`；逐帧 39 万行详细遥测放 `_work/`（已 `.gitignore`），不入 Git、不留脏文件。
3. **下游单帧像素与两阶段封签红线**：
   - `TensileAgent-Finetune` `video/16f` 在 RTX 4090 上强制单帧面积 **`W × H <= 865,000 px`**（例如 `960×720=691,200`、`900×900=810,000`、`1024×576=589,824`；**禁止生成 `1280×720=921,600`**）。
   - 严格遵循两阶段清单封签：上游仅产出源清单 `datasets/<version>/manifest.json` 并干净提交 Git；下游实体 `rsync` 复制后再由导入脚本写入已提交的上游 `git_head`、`working_tree_dirty == false` 与 `upstream.manifest_sha256` 合并生成 `tensile-virtual-dataset/1`，避免自指哈希死锁。

---

## §2 核心机制：64 项参数如何通过三层分解系统性改变整体拉伸视频结果

直接对 [docs/video-generation-parameters.md](video-generation-parameters.md) 中的 10 类 64 项参数做自由笛卡尔积，会产生 99% 以上违背材料力学或标签自相矛盾的废片（例如「陶瓷 + 大颈缩」、「未呈现破坏 + 夹口根部」）。

本方案将 64 项参数按因果依赖拆分为 **3 个正交层**，每改动任意一项参数，都通过明确的数学方程或渲染管线接口转化为**可测量、可追溯的三维几何/物理/画面/标签变化**：

```mermaid
flowchart LR
    subgraph L1["L1 物理与拓扑骨架层（18 项）"]
        A["A1-A4 材料与结构\nB1-B2, B7 外形/截面/缺口\nC1-C2, C6 装置/夹具/夹持态\nE1-E3, E5-E8, E11 破坏机制"]
    end
    subgraph L2["L2 三维连续参数与场景层（38 项）"]
        B["B3-B6 尺寸与标距\nC3-C5 嵌入/轴向/动静端\nD1-D6 应变场/颈缩/行程\nE4, E9-E10 破坏区/脱粘几何\nF1-F4 断后动力学/停机\nG1-G5 时间轴/锚点帧\nH1-H6 相机/视角/投影\nI1-I7 外观/灯光/标记"]
    end
    subgraph L3["L3 物理 ROI 与成像退化层（8 项）"]
        C["J1-J8 画幅/分辨率/帧率/\n运动模糊/景深/压缩噪声/\n前景遮挡与画面异常"]
    end

    L1 -->|"决定网格拓扑构造器\n与力学求解分支"| M["3D 求值网格与逐帧姿态\n+ 2D 试样投影包围盒\n+ 逐帧物理遥测"]
    L2 -->|"驱动一维材料坐标积分\n截面耦合缩放与刚体初速"| M
    M -->|"通过 2D 包围盒物理 ROI 紧裁\n+ 5.x Compositor / FFmpeg 退化"| OUT["最终 MP4 + 28 列 labels.csv\n+ 11 叶字段切片派生真值"]
    L3 --> OUT
```

### 2.1 数学内核：参数如何联动改变三维几何与运动结果

参考本仓已验证的连续材料坐标建模范式（见 `review/visual-space-20261121/replay/expansion_mesh.py:97-120`），所有非刚体形变均在初始一维材料坐标 $s \in [-L_{\text{end}}, +L_{\text{end}}]$（其中标距段 $[-L_g/2, +L_g/2]$、自由段 $[-L_{\text{grip}}, +L_{\text{grip}}]$、嵌入夹持段 $|s| \in [L_{\text{grip}}, L_{\text{end}}]$）上统一求值，确保**改任何一个参数，联动量自动协调、绝不穿模或脱节**：

1. **应变场与加载行程联动（`D1`–`D6` × `B3`–`B6` × `C3`–`C5`）**：
   - 定义平滑自由段遮罩 $m_{\text{free}}(s) \in [0, 1]$（在夹持嵌入段 $|s| \ge L_{\text{grip}}$ 严格为 `0`，确保正常夹持端零变形）；
   - 归一化加载进度 $p(f) \in [0, 1]$ 由 `D1`（匀速或分段加载曲线）与 `G2`–`G4`（加载起止与事件时刻）确定；
   - 局部轴向工程应变分布：
     $$\varepsilon(s, f) = m_{\text{free}}(s) \cdot \left[\varepsilon_{\text{uni}} \cdot p(f) + A_{\text{neck}} \cdot w_{\text{neck}}(p(f)) \cdot \exp\!\left(-\frac{(s - z_0)^2}{2\sigma_{\text{neck}}^2}\right)\right]$$
     - 增大 **`D2`（`stretch_factor`）** → 等比放大 $\varepsilon_{\text{uni}}$，同步拉长自由段并自动增大夹具总行程；
     - 增大 **`D4`（`neck_amplitude` $A_{\text{neck}}$）**、调整 **`D5`（`neck_sigma` $\sigma_{\text{neck}}$）** 与 **`D6`/`E4`（中心 $z_0$）** → 在材料坐标 $z_0$ 处形成更深或更宽的局部颈缩，并同步把后续断裂面锁定在 $z_0$；
   - 轴向位移通过材料坐标数值积分严格求得：
     $$u_z(s, f) = \int_{-L_{\text{end}}}^{s} \varepsilon(\xi, f)\,d\xi$$
   - 动夹具总行程自动联动为 $U_{\text{jaw}}(f) = u_z(+L_{\text{end}}, f)$（依 `C5` 分配至上动、下动或双向对拉），天然保证正常夹持时试样嵌入端与夹具唇缘误差 `< 1e-4`；
   - 横截面按局部体积守恒近似耦合收缩（圆截面各向同性，平板/薄膜允许宽厚指数 $\nu_w, \nu_h$ 满足 $\nu_w + \nu_h \approx 1$）：
     $$x'(s, f) = x_0 \cdot (1 + \varepsilon(s, f))^{-\nu_w}, \qquad y'(s, f) = y_0 \cdot (1 + \varepsilon(s, f))^{-\nu_h}$$
     因此改变 `D2`/`D4` 会**同步改变画面里的试样长度、局部收腰轮廓、最小截面积比与夹具开口距离**，而不是只做二维拉伸变形。

2. **破坏拓扑切换与事件结果联动（`E1`–`E11` × `F1`–`F4` × `C6`）**：
   - **`E1 = 未呈现破坏`（`A13`）**：$f$ 超过 `G2` 后到达停载时刻保持末态，断面重合顶点全程零分离，连通分量恒为 `1`。
   - **`E1 = 局部破坏但仍连接`（`A09` 开裂）**：断面网格按横向坐标划分两侧裂纹区与中央材料桥（宽度比 `bridge_width_ratio ∈ [0.18, 0.40]`）；$f \ge f_{\text{crack}}$ 后仅裂纹区顶点沿轴向平滑张开，中央桥保持重合零间隙，求值网格边图全程维持单连通分量；反例（表面划痕）锁定张开量为 `0`、`bridge_width_ratio = 1.0`。
   - **`E1 = 完全断裂` 且常规模式（`A01`–`A06`, `A08`）**：在 `E4`（受 `E3` 边界强约束：齐根 `0–0.05L` / 偏端 `0.10–0.22L` / 标距内 `0.35–0.65L`）切开成对重合断面，`E7` 控制断面起伏/锯齿/斜角（`E6`），`E8` 控制跨帧渐进裂开或相邻帧瞬断；断后依 `F1`–`F4` 决定动夹具是否停机、断片是否发生弹性回缩/阻尼摆动。
   - **`E2 = 界面脱粘`（`A07` 界面分离）**：网格切换为 **4–8 层显式厚度独立铺层子网格**；在 `E11` 指定时刻起，相邻层在 `E9`（脱粘长度）范围内施加法向分离场（幅度由 `E10` 控制）并叠加外层微屈曲外翻，逐帧审计层间净距 `> 0` 且无穿模。
   - **`E2 = 爆炸性断裂`（`A10`）**：在断裂前保持完整标距网格；在 `G4` 断裂帧切换为**纯 Python/NumPy 3D 各向异性 Voronoi 半平面切割**（`bmesh.ops.bisect_plane` 切成 15–35 个不等体积凸多面体，含 1–2 个合并大残段，总体积守恒误差 `< 1%`）；两端夹持区胞元保持 `kinematic=True` 作为参差残端，标距自由碎片切为 `kinematic=False` 并施加径向/轴向弹性释能初速度脉冲，经 Bullet Rigid Body 逐帧步进下落碰撞至下横梁接料防护托盘（`F2` 碎片数与 `F3`/`F4` 飞散阻尼共同决定空中飞散帧数与台面残骸分布）。
   - **`C6 = 未夹紧`（`A11`）vs `断后脱夹`（`A12`）**：
     - `A11`：主动解耦动夹具位移 $U_{\text{jaw}}(f)$ 与试样上端位移 $u_z(+L_{\text{end}}, f)$，使夹具行程远大于试样自身伸长（标距应变 `< 2%`），试样靠近夹口的表面刻度（`I7`）相对夹唇持续滑出直至完全脱出回弯，且试样全程未断；
     - `A12`：断前 100% 锁定夹持并施加可见受载伸长/变形（排除 `未夹紧`），仅在断裂帧 `G4` 或断后 2–8 帧触发一侧残段的脱夹滑落/弹射。

3. **光学、物理 ROI 与成像退化对视频结果的改变（`H1`–`H6` × `I1`–`I7` × `J1`–`J8`）**：
   - `H1`–`H6` 改变相机方位、倾角、取景范围与透视畸变，同时渲染器逐帧输出**试样 + 夹口 2D 投影像素包围盒**；
   - `J1`–`J2` 不再盲目整图缩扁，而是以 2D 投影包围盒为中心做**物理 ROI 紧裁**，精准产出下游三档画幅（`w_gt_400`、`w_200_400`、`w_le_200`），真实模拟下游 `data/roi/` 的瘦高/扁宽裁剪视角；
   - `J5`–`J8` 控制运动模糊、5.x Compositor 景深失焦、CRF 压缩伪影/传感器噪声及 3D/2D 前景遮挡；其中**关键区遮挡/重度失焦（`A14` 正例）** 会直接改变最终标签（`视频异常=是`，被遮挡的目标字段转 `无法判断`），而**非关键区轻遮挡/轻微画质波动（`A14` 反例）** 保留原标签不变（`视频异常=否`）。

---

### 2.2 全量 64 项参数工程映射表（A1–J8 逐项覆盖）

实施 `pipeline/schema/parameters.py` 时，以下 **64 项参数全部必须具名落入 Schema**（禁止漏项或隐式硬编码）：

#### A. 材料与结构（4 项，全属 L1）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **A1** | `material.family` | L1 | `enum(金属, 高分子, 复材, 陶瓷)` | 决定所属物理行为族、默认弹性/塑性区间与基础着色模型 | 强绑定 `A2`/`A3`/`E2` | Eval 跨四类配对；Train 按 14 族配额覆盖 |
| **A2** | `material.grade_name` | L1 | `str`（独立合成设定名，如 `cfrp_ud_0deg`） | 写入元数据与默认表面微观纹理组（不决定唯一颜色） | 必须与 `A1` 一致，禁止绑定真实源 | Eval/Train 使用独立命名集合 |
| **A3** | `material.structure` | L1 | `enum(均质, 层合, 编织, 纤维束)` | **切换网格拓扑**：均质单实体 / 4–8 层显式叠合 / 编织表面法线 / 多股并行子束 | `层合` 用于 A07；`纤维束` 用于干束/毛束反例 | 按模板族固定或族内枚举 |
| **A4** | `material.fiber_orientation` | L1 | `enum(平行, 斜交, 垂直, 不适用)` | 改变复材纹理方向、Voronoi 各向异性拉伸轴与斜裂纹角度 | 仅复材适用，联动 `E6`/`A3` | Eval A07/A10 锁 `平行`；Train 覆盖 `平行`/`斜交` |

#### B. 试样几何（7 项：B1/B2/B7 属 L1，B3–B6 属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **B1** | `geometry.profile` | L1 | `enum(圆棒, 平板, 狗骨, 窄条, 薄膜, 纤维束, 薄壁管)` | 改变整体轮廓、过渡肩部与画面长宽比例 | 强绑定 `B2` 与 `C2` 夹具适配 | 按模板族限定合法集合 |
| **B2** | `geometry.section` | L1 | `enum(圆形, 矩形, 薄片, 圆管, 纤维束)` | 改变截面顶点环构造、断面视觉形态与收缩公式（各向同性 vs 宽厚指数） | 联动 `B4`/`B5`/`D4` | 随 `B1` 确定 |
| **B3** | `geometry.free_length` | L2 | `float`（基准 `0.85–1.20×`） | 改变上下夹口间可见自由段长度，影响标距视觉占比与总行程 | 联动 `B6`/`C3`/`H4` 防出画 | Eval 同组锁定；Train Sobol 连续采样 |
| **B4** | `geometry.width_or_diameter` | L2 | `float`（基准 `0.75–1.30×`） | 改变试样横向像素宽，影响颈缩与裂纹开口可见性 | 联动夹具开口 `C2` 与 ROI 裁框 | Eval 锁定；Train Sobol 采样（硬守投影宽 `>= 18 px`） |
| **B5** | `geometry.thickness` | L2 | `float \| None`（圆截面为 `None`） | 改变侧面厚度视觉、层合板单层厚度与 3D 裂口深度阴影 | 联动 `B2`/`A3`/`E10` | 平板/条带/薄膜采样，圆棒留空 |
| **B6** | `geometry.gauge_span` | L2 | `tuple[float, float]`（初始材料坐标区间） | 划定模拟标距边界，直接决定 `E3`（标距内 vs 标距外）与标距线 `I7` 位置 | 与 `B3`/`C3` 协调，绝不越过夹唇 | 显式写入遥测，不冒充真实实验标距 |
| **B7** | `geometry.feature` | L1 | `enum(无特征, 过渡肩, 单侧缺口, 双侧缺口, 中心孔)` | 在网格上真实建模过渡肩、V/U 形缺口或圆孔，引导应力集中与开裂位置 | 有缺口时 `E4` 必须对齐缺口中心 | A09 金属板用缺口；Train 按族可选 |

#### C. 设备与夹持（6 项：C1/C2/C6 属 L1，C3–C5 属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **C1** | `fixture.machine_type` | L1 | `enum(门式机架, 单柱装置, 仅夹具与传力杆)` | 改变背景结构复杂度、立柱与下横梁接料台是否入画 | Eval 独占双柱伺服机架+接料台；Train 用独立机架族 | 严格双池分资产 |
| **C2** | `fixture.grip_type` | L1 | `enum(液压锯齿楔形, 开槽筒夹, 旧双楔, 螺栓压板, 气动平口, 灌封端套, 分瓣承肩座)` | 改变夹头几何造型、夹唇线条与端面接触形态 | Eval 独占 `液压锯齿楔形`；Train 用其余 6 种 | 6 轴资产隔离核心项 |
| **C3** | `fixture.embed_length` | L2 | `float`（基准 `0.80–1.25×`） | 改变夹具包裹试样端部的长度与 `A11` 滑出所需行程 | 正常夹持须保证末帧仍有正嵌入量 | Eval 锁定；Train Sobol 采样 |
| **C4** | `fixture.load_axis` | L2 | `enum(竖直, 水平, 倾斜)` | 改变加载方向与重力方向相对关系（影响 Bullet 刚体落台方向） | 含重力刚体（A10/A12）优先竖直或记录重力投影 | Eval 竖直为主；Train 覆盖竖/水/倾角 |
| **C5** | `fixture.motion_mode` | L2 | `enum(下定上动, 上定下动, 双向对拉)` | 改变画面中哪一端夹具移动及相机跟踪中心 | 必须与 `D1`/`F1` 行程一致 | Eval 下定上动为主；Train 覆盖三种 |
| **C6** | `fixture.clamp_state` | L1 | `enum(正常, 未夹紧)` | **`未夹紧` 直接切入夹具/试样解耦滑移求解器**，根本改变运动结果与标签 | 强绑定 `A11`，与 `A12`（断后脱夹）正交 | Eval 正负成对；Train 按 A11 配额 |

#### D. 加载与变形（6 项，全属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **D1** | `loading.displacement_profile` | L2 | `enum(近似匀速, 缓起加速, 分段停载)` | 改变加载端速度曲线、变形节奏与 8f/16f 帧间位移差 | 联动 `G2`–`G4` 与 `F1` | Eval 锁定同曲线；Train 多曲线采样 |
| **D2** | `loading.stretch_factor` | L2 | `float`（脆性 `0.005–0.03`；韧性 `0.08–0.55`） | 直接改变试样可见轴向伸长幅度与 `现象_伸长` 标签真值 | 联动夹具位移、构图取景 `H4` 防出画 | Eval 反例对齐；Train 族内连续采样 |
| **D3** | `loading.strain_distribution` | L2 | `enum(均匀, 局部集中)` | 控制变形是全标距均匀拉长还是集中于局部区 | 影响 `现象_颈缩` 与 `断裂模式` 证据 | A01/A13(颈缩)用局部集中，其余按族 |
| **D4** | `loading.neck_amplitude` | L2 | `float`（无颈缩 `0.0`；韧断 `0.6–3.5`） | 改变颈部截面最小面积比 $A_{\min}/A_0$，形成肉眼可见收腰 | 仅延性模板适用；体积近似守恒校验 | Eval A01 清晰颈缩；Train 连续覆盖弱/中/强 |
| **D5** | `loading.neck_sigma` | L2 | `float`（标距宽的 `0.12–0.35`） | 改变颈缩过渡区轴向宽窄（尖锐收腰 vs 宽缓收腰） | 须完整落入自由段，不得侵占夹口 | 随 `D4 > 0` 联动采样 |
| **D6** | `loading.neck_center` | L2 | `float`（材料坐标） | 移动颈缩发生的轴向位置 | **强制等于 `E4` 断裂中心**，不得越出 `E3` | 联动 `E3`/`E4` |

#### E. 破坏与断裂（11 项：E1–E3/E5–E8/E11 属 L1，E4/E9–E10 属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **E1** | `fracture.outcome` | L1 | `enum(未呈现破坏, 局部破坏但仍连接, 完全断裂)` | **最顶层结果开关**：决定全程连通、保留中央桥开裂，还是最终失去贯通 | 决定 `断裂状态` 与下游窗口角色 | Eval/Train 全覆盖三态 |
| **E2** | `fracture.mechanism` | L1 | `enum(韧性断裂, 脆性断裂, 半脆半韧断裂, 界面脱粘, 爆炸性断裂, 不适用)` | 切换断裂力学模式、Voronoi 碎裂、层间剥离或颈缩分离求解器 | 严禁违背 `A1`/`D4`；半脆半韧须双证据 | Eval 按缺口全覆；Train 按 14 族配额 |
| **E3** | `fracture.site_class` | L1 | `enum(标距内, 标距外非根部, 夹口根部, 不适用)` | 限定断裂带落于标距中段(`0.35–0.65L`)、偏端(`0.10–0.22L`)或齐根(`0–0.05L`) | 直接对应下游 `断裂位置` 分类 | Eval A05 三位置对照；Train 三类均衡 |
| **E4** | `fracture.site_coord` | L2 | `float`（初始材料坐标） | 精确移动整个破坏区上下位置，校验整区两端均不越过 `E3` 边界 | 联动 `D6`/`B6`/`C3` | 在 `E3` 合法区间内采样 |
| **E5** | `fracture.crack_init_count` | L1 | `enum(一处, 双侧, 多处, 不适用)` | 决定单侧边裂、双侧对向开裂（A09）还是多裂纹分叉（A10） | 联动 `E1`/`A09`/`A10` | A09 覆盖单/双侧；A10 强制多处 |
| **E6** | `fracture.crack_angle_deg` | L1 | `float`（横向 `0°±8°`；斜裂 `20°–50°`） | 改变断口倾角与裂纹扩展方向 | 联动 `A4`/`E7` | Eval 锁定；Train 连续覆盖横/斜裂 |
| **E7** | `fracture.surface_morphology` | L1 | `enum(较平直, 曲折锯齿, 参差纤维, 碎裂多面体)` | 改变断口三维几何起伏与断面光照阴影细节 | 与 `E2`/`A3` 匹配 | 陶瓷平直/微折、金属杯锥/锯齿、复材参差 |
| **E8** | `fracture.progression_frames` | L1 | `int`（突发 `1–2 帧`；渐进 `10–45 帧`） | 改变从首次开裂到完全失贯通的跨帧时长，影响 `fracture` 窗口视觉过程 | 强制 `G3 <= G4` 且 `G4 - G3 == E8/fps` | Eval 同组锁定；Train 覆盖突发与渐进 |
| **E9** | `fracture.debond_length` | L2 | `float`（基准 `0.75–1.30×`） | 改变 A07 层合板界面分离沿轴向扩展的长度 | 不得越出自由段与夹口边界 | 仅 A07 采样 |
| **E10** | `fracture.debond_opening` | L2 | `float`（基准 `0.75–1.35×`） | 改变 A07 相邻铺层法向张开间距，直接决定层间分离肉眼可见度 | 硬守投影间距 `>= 3 px` 且零穿模 | 仅 A07 采样 |
| **E11** | `fracture.event_order` | L1 | `enum(同时开始, 分层先于断裂, 开裂后断裂, 不适用)` | 决定界面分离/局部开裂与主断裂的时序先后关系 | A07/A09 按此排布遥测时间戳 | Train 覆盖同时与先后两种 |

#### F. 断后状态（4 项，全属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **F1** | `post.machine_stop_rule` | L2 | `enum(断后即停, 延迟续行停止, 全程不停)` | 决定断裂后动夹具是否继续张开拉大断口间隙 | 联动 `C5`/`G4`/`G5` | Eval 断后即停或短续行；Train 覆盖三种 |
| **F2** | `post.free_shard_count` | L2 | `int`（常规 `0`；爆炸 `15–35`） | 决定标距切割出的独立自由碎片数量（A10 含 1–2 个合并大残段） | 非爆炸族强制 `0`；爆炸族体积守恒 `<1%` | Eval A10 18–28 块；Train A10 15–35 块 |
| **F3** | `post.free_segment_motion` | L2 | `enum(静止, 弹性回缩摆动, 残段脱夹滑落, 刚体多向崩散)` | 决定断后自由端动作形态（直接区分常规断裂、A12 断后脱夹与 A10 爆炸） | 刚体必须逐帧步进烘焙，严禁悬空停滞 | 按模板族绑定 |
| **F4** | `post.motion_damping` | L2 | `float`（衰减时间 `0.3–1.8 s`） | 控制回缩摆动停止速度与碎片落台静置节奏，确保落入 `post` 观察期 | 联动 `G5` 断后时长 | Eval 锁在 0.4–1.0s；Train 连续采样 |

#### G. 视频时间轴（5 项，全属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **G1** | `timeline.duration_s` | L2 | `float`（Eval `10.0–12.0 s`；Train `10.0–18.0 s`） | 决定源视频总长度与下游可切窗口总数 | 严格保证 `total_frames = round(G1 * J3)` | **Eval 锁 10–12 s**；Train 10–18 s 准随机 |
| **G2** | `timeline.load_start_s` | L2 | `float`（`0.2–1.5 s` 或 `0.0` 预加载） | 控制加载起始前的静态基准帧时长 | 必须 `< G3` | Eval 锁 0.3–0.6s；Train 覆盖片中起载与预载 |
| **G3** | `timeline.first_crack_s` | L2 | `float \| None` | 首次出现几何裂口/滑移起始的模拟时刻 | `G2 < G3 <= G4`；写入遥测 | Eval 同组锁定；Train 随机落在中段 |
| **G4** | `timeline.final_separation_s` | L2 | `float \| None`（Eval 锁 `[4.5, 7.5] s`） | 最终失去贯通连接的权威事件时刻，直接决定下游 `pre`/`fracture`/`post` 切窗位置 | **Eval 必须落 `[4.5, 7.5] s`** 保三窗 `>= 3 s` | Eval 锁中段；Train 落 `[0.30*G1, 0.72*G1]` |
| **G5** | `timeline.post_observe_s` | L2 | `float`（`G1 - G4`，断裂片 `>= 3.2 s`） | 保证断后静止/脱夹/台面残骸有充足观察窗供下游切出 `post` 片段 | 断裂片强制 `G5 >= 3.2 s` | 随 `G1`/`G4` 自动计算并门禁校验 |

#### H. 拍摄构图（6 项，全属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **H1** | `camera.azimuth_deg` | L2 | `float`（正面 `0°`；斜角 `±8°..±35°`） | 改变三维立体侧视感、夹具厚度与裂纹深度可见度 | 禁止遮挡夹口与断口 | Eval 锁 `±12°` 内；Train 覆盖 `±35°` |
| **H2** | `camera.elevation_deg` | L2 | `float`（平视 `0°`；俯仰 `±5°..±18°`） | 改变下横梁接料台可见面积与夹唇遮挡关系 | 爆炸族微俯视（`+6°..+14°`）保接料台可见 | Eval 锁定；Train 连续采样 |
| **H3** | `camera.roll_deg` | L2 | `float`（Eval `0°`；Train `0°` 或 `±20°/±45°/±70°`） | 倾斜加载轴在画面中的呈现角度，消除模型对竖直构图的过拟合 | 单条视频内恒定，不晃动 | Eval 0°；Train 约 25% 施加倾角 |
| **H4** | `camera.framing` | L2 | `enum(完整机架, 两端夹具与试样, 紧景试样)` | 决定试样占画面像素比例与上下文（机架/接料台）可见性 | Eval 爆炸用完整机架含接料台；Train 覆盖三档 | 同步输出 2D 试样包围盒供 L3 裁剪 |
| **H5** | `camera.offset_xy` | L2 | `tuple[float, float]`（居中 `±12%`；出画异常 `>35%`） | 偏移试样在画框中的位置；过大偏移用于构造 A14 出画视频异常 | 常规样本硬守试样与双夹口全程在画内 | Eval 居中；Train 常规轻微抖动、A14 故意偏移 |
| **H6** | `camera.projection` | L2 | `enum(正交, 透视)` + `lens_mm` | 透视产生近大远小真实感与纵深；正交保留等比例视图 | **Eval 锁 `PERSP 60–75mm`**；Train 混用正交与 `35–45/100mm` | 6 轴隔离项，光栅器需 `1/z` 透视校正 |

#### I. 外观与场景（7 项，全属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **I1** | `appearance.render_style` | L2 | `enum(fast_raster, blender_workbench, blender_eevee_pbr)` | **直接决定渲染引擎与画风域** | **Eval 锁 `blender_eevee_pbr`；Train 仅限前两者** | 引擎硬隔离核心开关 |
| **I2** | `appearance.specimen_hex` | L2 | `str`（`#RRGGBB` 离散白名单） | 改变试样基色，解耦颜色与材料/异常类别的伪相关 | Eval 全色表距 Train+`visual-space` 34 色 `ΔE >= 15.0` | 同组反事实配对强制同色 |
| **I3** | `appearance.surface_finish` | L2 | `enum(拉丝金属, 哑光陶瓷, 编织碳纤, 丝光高分子, 粗糙磨砂, 半透明)` | 改变高光粗糙度、各向异性反射与表面法线纹理 | 联动 `I6` 光照防止过曝吞没裂纹 | Eval 用真实 PBR 节点；Train 用顶点/程序着色 |
| **I4** | `appearance.fixture_hex` | L2 | `str`（`#RRGGBB` 离散白名单） | 改变夹具与机架涂装色，拉开试样与夹具前景/背景对比度 | 同样纳入双池 `ΔE >= 15.0` 防泄漏校验 | 双池独立离散表 |
| **I5** | `appearance.background_type` | L2 | `enum(纯色板, 渐变灰, 简化工业墙, 实验室光学台)` + `bg_hex` | 改变背景视觉复杂度，避免背景与标签形成捷径 | 背景色纳入 `ΔE >= 15.0`；试样-背景对比度 `>= 12 ΔE` | Eval 实验室背景；Train 纯色/渐变/简化墙 |
| **I6** | `appearance.lighting_preset` | L2 | `enum(正面柔光, 侧逆轮廓光, 三点实验室光, 强顶光)` | 改变断面/裂纹沟槽阴影对比度与金属反光特征 | 渲染后检查 0 黑帧且断口不过曝 | Eval 三点实验室光；Train 多光照随机 |
| **I7** | `appearance.markers` | L2 | `enum(无, 标距横线, 夹口参考刻度, 散斑纹理, 假引伸计臂)` | 为 `A11` 提供清晰夹口滑移参照刻度，为 `A14` 提供前景遮挡物 | 标距线与 `B6` 同步随材料坐标运动 | A11 必带夹口刻度；Train 随机加散斑/标距线 |

#### J. 成像与画质（8 项，全属 L3）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **J1** | `imaging.aspect_and_band` | L3 | `enum(w_gt_400, w_200_400, w_le_200)` + 裁幅比例 | **以 2D 试样投影包围盒做物理 ROI 紧裁**，直接决定落入下游哪一画幅档 | 严禁全景整图缩扁；`w_le_200` 保试样有效像素宽 | Eval 主 `w_gt_400` + 6 源 `w_200_400`；Train 覆盖三档（50%/30%/20%） |
| **J2** | `imaging.resolution` | L3 | `tuple[int, int]`（如 `960×720`, `900×900`, `320×640`, `180×540`） | 决定成片像素尺寸与细微裂纹/碎片的像素解析度 | **全局硬红线：`W × H <= 865,000 px`**（禁 `1280×720`） | 严格随 `J1` 派生并受像素面积守卫校验 |
| **J3** | `imaging.fps` | L3 | `enum(24, 30)` | 决定时间采样密度与权威帧号 `after_frame = round(G4 * J3)` | 与 `G1`–`G5` 帧号强绑定 | Eval 锁 `30 fps`；Train 混用 `24 / 30 fps` |
| **J4** | `imaging.substeps_per_frame` | L3 | `int`（常规 `1`；刚体/运动模糊 `4–8`） | 决定物理刚体步进精度与 EEVEE 运动模糊子采样平滑度 | 仅记入仿真元数据，不冒充相机真实帧率 | A10 刚体固定 `substeps >= 6` |
| **J5** | `imaging.motion_blur_shutter` | L3 | `float`（`0.0` 无；`0.35–0.50` 真实高速；`>=0.9` 异常模糊） | 为高速爆炸碎片增加自然拖影；极端值用于 A14 异常 | EEVEE 原生快门 / FFmpeg `tmix` | Eval A10 用 `0.40`；Train 按族分级 |
| **J6** | `imaging.defocus_radius` | L3 | `float`（`0.0` 清晰；`1–2 px` 轻景深；`>=12 px` 重度失焦） | 经 Blender 5.x `CompositorNodeDefocus`/`Blur` 改变对焦清晰度 | `>=12 px` 仅用于 A14 视频异常正例 | Eval A14 重度失焦对照；Train 少量轻景深 |
| **J7** | `imaging.crf_and_noise` | L3 | `crf ∈ [16, 34]`, `noise_sigma ∈ [0, 14]` | 模拟真实实验室监控/手机拍摄的压缩块效应与传感器颗粒 | 常规样片 `crf <= 26` 防抹平细裂纹 | Eval `crf=18` 干净；Train 连续覆盖干净至中度压缩 |
| **J8** | `imaging.occlusion` | L3 | `enum(无, 非关键角落遮挡, 关键断口遮挡, 关键夹口遮挡)` | 叠加 3D 前景物体（防护网柱/挡板）或 2D 遮挡块，直接决定 `视频异常` 与受影响标签 | 非关键遮挡覆盖断口/夹口面积必须 `== 0`；关键遮挡 `>= 65%` | Eval A14 严格三联对照；Train 少量非关键增强泛化 |

---

## §3 14 个行为模板族（`A01`–`A14`）详细规格与精确配额

### 3.1 模板族几何、动力学与自动硬门禁表

| 族 | 名称 | 核心几何与运动构造 | 关键自动门禁阈值（失败自动丢弃重采） | Eval 主源 (30) | Train 配额 (1,080) | Train 引擎分配（光栅 / Workbench） |
|---|---|---|---|---:|---:|---|
| **A01** | `metal_ductile_neck` | 圆棒/平板，先均匀伸长再局部高斯颈缩，断面锯齿/杯锥分离 | `local_neck_ratio ∈ [0.35, 0.78]`（局部相对收缩）；`max_grip_slip < 1e-4`；断后彻底分离 | 1 | 110 | 95 / 15 |
| **A02** | `metal_brittle_snap` | 圆棒/窄板，断前应变 `< 3%`，整截面 1–2 帧快速分离 | `pre_strain < 0.03`；`max_grip_slip < 1e-4`；`E8 <= 2` | 1 | 70 | 60 / 10 |
| **A03** | `polymer_elongation_ductile` | 哑铃/圆绳/宽带，大伸长（15%–55%），断后弹性回缩衰减 | `pre_strain >= 0.15`；`local_neck_ratio >= 0.96`（均匀无颈缩）；全程无出画；回缩单调衰减 | 0* | 90 | 75 / 15 |
| **A04** | `polymer_brittle_strip` | 窄平条/厚条，小变形无颈缩快断 | `pre_strain < 0.04`；`neck_amplitude == 0`；`local_neck_ratio >= 0.98` | 0* | 60 | 55 / 5 |
| **A05** | `polymer_film_grip_root` | 薄膜/金属窄带，断口精确落在齐根(`0–0.05L`)、偏端(`0.10–0.22L`)或标距内(`0.35–0.65L`) | 整个裂区坐标严守 `E3` 边界；上下夹唇全程可见 | 4 | 90 | 75 / 15 |
| **A06** | `composite_brittle_snap` | 碳纤/玻纤单层或无分层层合板，横贯快断，无分层无碎片 | `free_shard_count == 0`；`debond_opening == 0` | 2 | 70 | 60 / 10 |
| **A07** | `composite_interface_delam` | 4–8 层显式独立厚度子网格，界面张开+外层微屈曲+主断裂 | 实测相邻层净距 `> 0`；零穿模；层间投影开口 `>= 3 px` | 2 | 90 | 75 / 15 |
| **A08** | `ceramic_brittle_snap` | 氧化铝/氮化硅/微晶玻璃，极小变形（`< 1.5%`）脆断 | `pre_strain < 0.015`；断面清晰可见正间隙 | 2 | 60 | 55 / 5 |
| **A09** | `partial_crack_connected` | 陶瓷扁条/缺口金属板，单或双侧 3D 裂口向中推进保留中央桥（反例：表面划痕开口 `=0`） | **按变体分支**：`pos` 全程单连通 + 投影裂口宽 `>= 3 px` + 桥宽比 `[0.18, 0.40]`；`neg`(划痕) 全程单连通 + 裂口开口 `== 0` + 桥宽比 `== 1.0` | 4 | 90 | 75 / 15 |
| **A10** | `explosive_fragmentation` | CFRP 扁条 / 陶瓷玻璃圆棒，3D Voronoi 15–35 凸多面体 + Bullet RB 落台（反例：2 截快断 / 局部毛束） | **按变体分支**：`pos`(爆炸) `free_shard_count ∈ [15, 35]`、体积误差 `< 1%`、事件后 `[+2,+15]` 帧视野内运动碎片体积 `>= 60%`、末态悬浮 `== 0`；`neg`(局部毛束/单裂反例) `free_shard_count == 0` 且通过对应断口/毛束几何检查 | 4 | 100 | 20*(简化弹道)* / 80*(Bullet RB)* |
| **A11** | `unclamped_slip_pullout` | 高分子带/金属板带夹口参考刻度，上夹具与试样解耦滑移或完整脱出（反例：有效夹持伸长） | **按变体分支**：`pos`(未夹紧) 终态相对滑移 `>= 0.35 * embed`、标距应变 `< 0.02`、单连通；`neg`(有效夹持伸长反例) `max_grip_slip < 1e-4`、`pre_strain >= 0.12`、`local_neck_ratio >= 0.96`、单连通 | 4 | 90 | 75 / 15 |
| **A12** | `post_fracture_degrip` | 高分子带/金属板，断前 100% 锁定夹持并明显受载，断裂后 2–8 帧残段滑脱 | 断前 `max_grip_slip < 1e-4` 且 `pre_strain >= 0.05`；断后残段位移脱离夹唇 | 2 | 60 | 50 / 10 |
| **A13** | `intact_load_hold` | 金属颈缩停载 / 高分子伸长停载，全程未断裂 | 全程单连通分量 `== 1`；无裂口、无滑移；高分子停载额外校验 `local_neck_ratio >= 0.96` | 0* | 50 | 45 / 5 |
| **A14** | `video_anomaly_control` | 关键区 3D 遮挡 / 5.x Compositor 重度失焦 / 出画（正例）vs 干净 / 同面积非关键遮挡（反例） | **按变体分支**：`pos`(关键异常) 目标区遮挡 `>= 65%` 或 `defocus_radius >= 12 px`；`neg`(干净/非关键) 目标区遮挡 `== 0%` 且 `defocus_radius == 0` | 4 | 50 | 45 / 5 |
| **合计** | — | — | — | **30** *(+6 ROI = 36)* | **1,080** | **860 (79.6%) / 220 (20.4%)** |

> *说明：① `local_neck_ratio` 定义为同一帧内标距最小完整截面积与标距非颈缩参考截面积之比（$A_{\min} / A_{\text{gauge\_ref}}$），用于严格区分「局部颈缩」与「均匀大伸长引起的整体截面积等比缩小」；② A09/A10/A11/A14 全部门禁均按配置字段 `variant ∈ {"pos", "neg"}` 分支执行，确保反事实负例不会被正例门禁误杀；③ A03/A13 在 Eval 中由 A11 的「有效夹持纯伸长无断裂反例」间接覆盖，在 `eval_plan.json` 中显式写入 `secondary_coverage_archetypes: ["A03", "A13"]`，防自动配额检查误报缺失。*

### 3.2 `eval-virtual-v1` 36 条源片精确反事实配对清册（直接对应 `eval_pairs.json`）

每条源片锁定总时长 **10–12 秒**、断裂锚点 **`[4.5 s, 7.5 s]`**（保证下游 `virtual.py` 切出 4 秒 `pre`、`fracture`、`post` 三窗）。其中共享同一负例的三联（如 `A06-1` / `A07-碳纤` / `A10-碳纤`）强制锁定**完全一致的三联外观参数（试样、夹具、机位、灯光、时长、时刻）**，确保每对均满足首帧 `SSIM >= 0.99` 门禁：

| 配对组 | 目标评测字段 | 正例源 ID（角色） | 负例源 ID（角色） | 涉及源数 | 说明 |
|---|---|---|---|---:|---|
| **M1 爆炸性断裂（三联 × 2 材料）** | `异常情况.爆炸性断裂` | `veval_v1_exp_cfrp_pos` (`fracture`)<br>`veval_v1_exp_cfrp_pos` (`fracture`)<br>`veval_v1_exp_cer_pos` (`fracture`)<br>`veval_v1_exp_cer_pos` (`fracture`) | `veval_v1_cfrp_snap_base` (`fracture`, 2截脆断)<br>`veval_v1_exp_cfrp_broom` (`fracture`, 局部毛束)<br>`veval_v1_cer_snap_base` (`fracture`, 2截脆断)<br>`veval_v1_exp_cer_single` (`fracture`, 单裂脆断) | 6 源 *(A10=4 + A06=1 + A08=1)* | 2 材料 × 3 态，构成 4 对反事实；同时产出 2 源 `脆性断裂` |
| **M2 未夹紧 vs 断后脱夹（三联 × 2 材料）** | `异常情况.未夹紧` & `断裂现象.断后脱夹` | `veval_v1_slip_poly_pos` (`unclamped`)<br>`veval_v1_slip_metal_pos` (`unclamped`)<br>`veval_v1_degrip_poly_pos` (`fracture`)<br>`veval_v1_degrip_metal_pos` (`fracture`) | `veval_v1_slip_poly_neg` (`no_fracture`, 有效伸长)<br>`veval_v1_slip_metal_neg` (`no_fracture`, 有效伸长)<br>`veval_v1_slip_poly_pos` (`unclamped`, 断前滑移)<br>`veval_v1_slip_metal_pos` (`unclamped`, 断前滑移) | 6 源 *(A11=4 + A12=2)* | 严格解耦 `未夹紧` 与 `断后脱夹`；2 条 `*_neg` 同步承担 A03/A13 覆盖 |
| **M3 开裂与界面分离** | `断裂现象.开裂` & `断裂现象.界面分离` | `veval_v1_crack_cer_pos` (`no_fracture`)<br>`veval_v1_crack_metal_pos` (`no_fracture`)<br>`veval_v1_delam_cfrp_pos` (`fracture`)<br>`veval_v1_delam_gfrp_pos` (`fracture`) | `veval_v1_crack_cer_neg` (`no_fracture`, 划痕)<br>`veval_v1_crack_metal_neg` (`no_fracture`, 划痕)<br>`veval_v1_cfrp_snap_base` (`fracture`, **与 M1 共享三联外观**)<br>`veval_v1_gfrp_snap_neg` (`fracture`, 无分层) | 7 源 *(A09=4 + A07=2 + A06=1)* + 1 陶瓷脆断补充(`A08`第2源 `veval_v1_cer_snap_rod`) = **8 源** | 开裂 2 对 + 界面分离 2 对；`A06-1` 碳纤无分层与 M1/M3 锁同外观三联 |
| **M4 稀疏位置 + 金属脆/韧 + 视频异常** | `断裂位置` / `断裂模式` / `异常情况.视频异常` | 位置：`veval_v1_site_film_root`, `veval_v1_site_metal_root`, `veval_v1_site_metal_outside` (`fracture`)<br>脆韧：`veval_v1_metal_brittle_pos` (`fracture`)<br>异常：`veval_v1_anom_occl_key` (`coverage`), `veval_v1_anom_defocus_key` (`coverage`) | 位置对照：`veval_v1_site_metal_gauge` (`fracture`)<br>韧断对照：`veval_v1_metal_ductile_neg` (`fracture`)<br>异常对照：`veval_v1_anom_clean` (`fracture`), `veval_v1_anom_occl_nonkey` (`fracture`) | 10 源 *(A05=4 + A01=1 + A02=1 + A14=4)* | 覆盖齐根/偏端/标距内、金属脆/韧对照、以及关键/非关键视频异常 |
| **ROI 退化对照（`w_200_400`）** | 中低画幅退化诊断（爆炸 / 未夹紧 / 开裂各 1 对） | `veval_v1_lowres_exp_pos`<br>`veval_v1_lowres_slip_pos`<br>`veval_v1_lowres_crack_pos` | `veval_v1_lowres_exp_neg`<br>`veval_v1_lowres_slip_neg`<br>`veval_v1_lowres_crack_neg` | **+6 源** *(3 对完整配对)* | 独立 `source_id` 满足 `score.py` 跨源配对规则及 `>= 3` 独立源统计门槛，物理 ROI 紧裁宽度 `280–360 px` |

---

## §4 6 轴防泄漏硬隔离规格（含实测色板指纹与 AST 门禁）

为保证微调后的 `Qwen3-VL-8B` 在 `eval-virtual-v1` 上反映真实物理视觉理解而非「渲染风格/色板/夹具记忆」，`pipeline/gates/anti_leakage.py` 必须在渲染前与打包前双端强校验以下 **6 条硬隔离规则**：

1. **命名空间与种子空间隔离**：
   - Train 仅允许 `vtrain_v1_*` 与 `seed ∈ [100_000_000, 499_999_999]`；
   - Eval 仅允许 `veval_v1_*` 与 `seed ∈ [900_000_000, 999_999_999]`；
   - 两集合交集必须为 `∅`。
2. **渲染引擎硬隔离（守住既有设计失效条件 #3）**：
   - `train-aug-v1` 元数据中 `render_engine` 仅允许 `fast_raster` 或 `BLENDER_WORKBENCH`，**严禁出现 `BLENDER_EEVEE` 或 `CYCLES`**；
   - `eval-virtual-v1` 强制 `render_engine == "BLENDER_EEVEE"` 且 `camera_type == "PERSP"`（60–75 mm）。
3. **资产目录物理分仓 + AST 静态零导入测试**：
   - Eval 独占 `pipeline/assets/eval_assets/` 与 `pipeline/engines/blender_eval/`；
   - Train 使用 `pipeline/assets/train_assets/`、`pipeline/engines/fast_raster/` 与 `pipeline/engines/blender_train/`；
   - `tests/test_pipeline_schema_and_isolation.py` 解析全部 `eval_assets`/`blender_eval` Python 文件的 AST，断言其 `import` / `from ... import` 语句**绝对不引用** `train_assets`、`fast_raster`、`blender_train`、`generator` 或 `review`。
4. **全矩阵色板 CIELAB `ΔE >= 15.0` 排除球（覆盖试样、背景、夹具三类颜色）**：
   - **既有训练池实测已占用基色**（从 `review/visual-space-20261121/scene-index.csv` 实测提取，去重后全部受排除球保护）：
     `#429D96`, `#49AFD7`, `#595D65`, `#5B6370`, `#5D6772`, `#5F9FAA`, `#637583`, `#93816C`, `#956589`, `#986C9D`, `#9BAD71`, `#9BB5AE`, `#9D5239`, `#AB7695`, `#ABAC70`, `#B5BAB9`, `#B7B9C4`, `#BD925E`, `#BDD2DB`, `#BE905B`, `#C37A49`, `#C47F59`, `#C8CED0`, `#CB9677`, `#CC7751`, `#CCA77C`, `#D8AB48`, `#D9A757`, `#DBC071`, `#E2D8CA`, `#E5D8BD`, `#E9E5DF`, `#EC795F`, `#F2E5D3`（共 34 色）。
   - **Eval 独占离散 PBR 色表**：在 Phase 1 预先锁定试样、夹具、背景三类离散 hex 色值（如 Phase 0 已验证的 `#1B2028` `ΔE=27.3`、`#B92942` `ΔE=29.4`、`#E09EB5` `ΔE=17.5`，再扩展至满足全部 36 源所需的独立金属/复材/高分子/陶瓷/机架/背景色），并锁死 **Train 扩展离散色表白名单必须位于全部 Eval 色值 `CIELAB ΔE >= 15.0` 排除球之外**。CI 单测直接计算全矩阵 `min_delta_e`，小于 `15.0` 立刻红灯阻断。
5. **反事实双门禁（防捷径 + 防微弱机制假通过）**：
   - 同组 `pair_id` 的 `pos` 与 `neg` **首帧（Frame 0）必须满足 `SSIM >= 0.99`**（确保在事件发生前无法凭颜色/背景/机位区分正负）；
   - 事件发生后峰值 ROI 差异必须满足 **`roi_peak_ssim <= 0.985` 且 `changed_pixels_ge40 >= 800`**（继承 Phase 0 `audit_report.json` 口径，确保正负物理差异在画面上确实清晰可辨）。
6. **零真实源引用隔离**：
   - 两批全部源片强制 `reference_source_id: null`、`real_source_ids: []`，彻底切断与 110 条真实源（尤其 `eval-test-v1` 与 `DEC-007` 排除源）的任何传递关联。

---

## §5 双轨渲染引擎与 Blender 5.2.1 工程实现指南

### 5.1 `pipeline/engines/blender_eval/`（Eval 独占 `BLENDER_EEVEE` PBR）

必须严格规避本机 Blender 5.2.1 LTS 已实测验证的 **3 个运行时陷阱**：
1. **3D Voronoi 切割（禁 `cell_fracture`）**：本机未预装 `object_fracture_cell` 插件。`voronoi_explosive.py` 必须用纯 Python + NumPy 生成 15–35 个各向异性 Voronoi 种子点，对每个胞元用相邻垂直平分面循环调用 `bmesh.ops.bisect_plane(..., clear_outer=True, use_snap_center=False)` 切割标距凸体并 `bmesh.ops.contextual_create` 封口，可选合并 1–2 对相邻胞元作为大残段。切割后求和各碎片体积与原标距体积比对，误差必须 `< 1%`。
2. **无头 Bullet Rigid Body 逐帧步进/烘焙**：在 `--background` 模式下直接 `scene.frame_set(target_frame)` 不会推进刚体物理（碎片会静止悬空）。必须先逐帧执行 `for f in range(1, total_frames + 1): scene.frame_set(f)` 或调用 `bpy.ops.ptcache.bake_all(bake=True)`，再执行审计或跳帧渲染。夹持端残段保持 `rigid_body.kinematic = True`，标距自由碎片在断裂帧切换 `kinematic = False` 并赋予径向+轴向初速度脉冲，下横梁带唇边接料托盘设为 `PASSIVE` 碰撞体接住落地碎片（保证末态无悬浮、台面留存清晰残骸证据）。
3. **Blender 5.x 合成器 API**：`scene.node_tree` 已废弃。`compositor_anomaly.py` 实现重度失焦/运动模糊时，必须显式 `ng = bpy.data.node_groups.new("EvalAnomalyComp", "CompositorNodeTree"); scene.compositing_node_group = ng`，并连接 `CompositorNodeRLayers` → `CompositorNodeBlur` / `CompositorNodeDefocus` → `CompositorNodeComposite`。

### 5.2 `pipeline/engines/fast_raster/`（Train 80% 主力高速引擎）

- **透视校正升级**：现有 `review/visual-space-20261121/replay/raster.c`（24 行）仅做正交屏幕空间线性插值。`pipeline/engines/fast_raster/raster_core.c` 升级支持透视投影时，必须先在相机空间执行近平面裁剪（`z_cam > z_near`），在光栅化重心插值中对深度与顶点颜色采用 **`1/z` 透视校正插值**，避免大倾斜角或近景试样出现深度撕裂与着色扭曲。
- **跨平台编译与离线单测隔离**：渲染运行时按平台自动编译共享库至 `_work/build/libraster_core.{dylib,so}`（已 `.gitignore`，不污染源码树）；离线单元测试（`tests/`）仅测试纯 Python 网格求值、包围盒投影与遥测逻辑，**零 C 编译依赖**，确保 Ubuntu CI 无痛通过。
- **多核与流式编码**：使用 `ProcessPoolExecutor(max_workers=8)`（保留 2 核给系统与 `ffmpeg`），单进程通过 `subprocess.Popen(["ffmpeg", ..., "-f", "rawvideo", "-pix_fmt", "rgb24", "-i", "-", ...])` 直接把帧字节送进编码器，**零中间 PNG 落盘**。

### 5.3 `pipeline/engines/blender_train/`（Train 20% `BLENDER_WORKBENCH` + Bullet 刚体）

- 强制 `scene.render.engine = 'BLENDER_WORKBENCH'`（关闭 EEVEE 与 PBR 节点），使用 `pipeline/assets/train_assets/` 的独立机架、夹具与训练色板白名单，重点产出 **~80 条真实 Bullet 刚体爆炸碎裂**（与 Eval 采用不同的碎片数范围、相机焦段 35–45 mm、无 PBR 材质）与 **~140 条三维立体多视角长源**（开裂、层合界面分离、未夹紧、断后脱夹、遮挡失焦）。
- 支持 `--resume` 断点续跑、精确记录每条真实 `render_seconds`，单条编码并过门禁后立刻删除临时 PNG 帧目录。

### 5.4 `pipeline/engines/postprocess/imaging.py`（L3 物理 ROI 紧裁与画幅三档）

下游 `frames.py:72` 以帧宽度划分画幅档（`w_le_200: W <= 200`；`w_200_400: 200 < W < 400`；`w_gt_400: W >= 400`），而真实低画幅来自竖向/横向试样紧裁 ROI。因此 `imaging.py` **禁止对全景机架直接等比缩扁**，必须执行两步物理 ROI 构造：

1. 读取渲染阶段记录的逐帧试样+双夹口 2D 投影像素包围盒的并集 `(x_min, y_min, x_max, y_max)`；
2. 依目标画幅档构造紧裁框并按需轻度缩放（所有档位均校验 `W × H <= 865,000 px` 且为偶数宽高适配 `yuv420p`）：
   - `w_gt_400`：保留完整机架或宽视场（如 `960×720`、`900×900`、`720×960`）；
   - `w_200_400`：以试样+双夹口包围盒加 `15%–25%` 边距紧裁，导出宽度落在 `240–360 px`（如 `300×640` 或 `320×576`），保持试样有效像素宽清晰可判；
   - `w_le_200`（仅 Train 覆盖 20% 比例）：以试样+双夹口包围盒加 `8%–15%` 紧裁，导出宽度落在 `160–200 px`（如 `180×540`），若细微特征（如微裂纹）在此裁幅下投影宽度 `< 1.5 px`，自动在派生标签中将该特征降级为 `无法判断`（绝不硬标伪正例）。

---

## §6 11 叶字段确定性切片标签派生矩阵（严格对齐下游 `docs/label.md`）

下游片段层（`TensileAgent-Finetune/docs/label.md`）已按 `DEC-004` 移除模式/位置的「无」取值，共有 **5 大类 11 个叶字段**（3 单选 + 8 多选三值 `是/否/无法判断`）：
- **单选 3 项**：
  1. `断裂状态` ∈ `{未断裂, 发生断裂, 已断裂, 无法判断}`
  2. `断裂模式` ∈ `{脆性断裂, 韧性断裂, 半脆半韧断裂, 无法判断}`
  3. `断裂位置` ∈ `{标距内, 标距外非根部, 夹持根部, 无法判断}`
- **多选三值 8 项**（均取 `{是, 否, 无法判断}`）：
  - `异常情况`：`未夹紧`、`视频异常`、`爆炸性断裂`
  - `断裂现象`：`伸长`、`颈缩`、`开裂`、`界面分离`、`断后脱夹`

### 6.1 确定性派生硬规则（必须以纯函数实现并 100% 通过 `score.extract()` 零冲突校验）

对于 `train-aug-v1` 的任意一个预规划下游切窗 `[f_start, f_end)`（给定该源片的模板族 `arch`、参数配置、该窗内实测物理遥测与 16f/8f 落地帧集合 $S_K$），**逐窗独立计算并落盘**（绝不让同源的多个 `pre` 或 `post` 窗共享单一 `role` 级标签）：

> **颈缩与均匀伸长解耦红线（对齐 `docs/DESIGN.md §2.1` 与 `docs/label.md §7`）**：在体积守恒近似下，均匀大伸长（如 A03 工程应变 $\varepsilon=0.25$）也会令整体截面积比 $A_{\min}/A_0 = 1/1.25 = 0.80$ 下降。因此 `断裂现象.颈缩` **严禁使用绝对面积比 $A_{\min}/A_0$ 判定**，必须统一使用**局部相对收缩比 `local_neck_ratio` $= A_{\min} / A_{\text{gauge\_ref}}$**（同一帧内标距最小完整截面相对标距非颈缩参考截面之比，叠加 `D3 == 局部集中`）：仅当窗内 `local_neck_ratio <= 0.85` 才标 `颈缩=是`；`local_neck_ratio >= 0.96`（含全部均匀拉伸高分子）标 `颈缩=否`；临界区 `(0.85, 0.96)` 标 `无法判断`。

| 窗口角色 | 适用条件 | `断裂状态` | `断裂模式` | `断裂位置` | `异常情况`（未夹紧 / 视频异常 / 爆炸性断裂） | `断裂现象`（伸长 / 颈缩 / 开裂 / 界面分离 / 断后脱夹） |
|---|---|---|---|---|---|---|
| **`pre`** | `f_end <= first_crack_frame` 且无关键遮挡 | `未断裂` | 强制 `无法判断`（仅若该窗内已见明显局部颈缩达标且确属 A01 可按 `docs/label.md:45` 或保守统一填 `无法判断`——**本方案为防噪声统一保守填 `无法判断`**） | `无法判断` | `否` / 按 J8 实测(`否`) / `否`（未断裂与爆炸互斥） | `伸长`=`是`(若窗内 $\Delta\varepsilon \ge 0.06$) / `否`($\le 0.015$) / `无法判断`(临界)；`颈缩`=`是`(若窗内 **`local_neck_ratio <= 0.85`** 且 `D3==局部集中`) / `否`(`>= 0.96`) / `无法判断`；`开裂`=`否`；`界面分离`=`否`；`断后脱夹`=`否` |
| **`fracture`** | 窗内同时包含 `before_frame` 与 `after_frame` 且 $S_K$ 命中关键事件 | `发生断裂` | **严守 `docs/label.md:50` 证据门槛 2**：<br>• A01(韧断)：窗内可见局部颈缩(`local_neck_ratio <= 0.85`)→`韧性断裂`，否则`无法判断`；<br>• A02/A04/A06/A08/A10(脆断)：仅当断前可见受载段 `>= 1.2 s` 且全程无明显塑性变形→`脆性断裂`，**短窗无断前对比则强制 `无法判断`**；<br>• A03/A05/A07/A12：按窗内实测伸长/局部颈缩证据定，**绝不把「均匀伸长+快断」自动标成 `半脆半韧断裂`** | 仅当双夹口在窗内均可见时按 `E3` 填 `夹持根部`/`标距外非根部`/`标距内`；任一夹口出画或被遮挡则 `无法判断` | `未夹紧`=`否`(正常夹持)；`视频异常`=`否`(常规窗)；`爆炸性断裂`=`是`(仅 A10 `pos` 且 $S_K$ 命中碎片飞散或台面残骸) / `否`(非爆炸且断口清晰) | `伸长` 按窗内断前 $\Delta\varepsilon$ 三值判定；`颈缩` 按 **`local_neck_ratio`**（`<=0.85`/`>=0.96`）三值判定；`开裂`=`是`(若存在可见跨帧裂纹扩展且投影 $\ge 3\text{ px}$ 或 A09 渐进全断) / `否`(无可见渐进裂纹且清晰)；`界面分离`=`是`(仅 A07 且投影开口 $\ge 3\text{ px}$)/`否`；`断后脱夹`=`是`(仅 A12 且 $S_K$ 命中残段脱夹)/`否` |
| **`post`** | `f_start > after_frame` | `已断裂` | **严守 `docs/label.md:77` 诚实度**：纯断后切片看不见断前形变过程，强制 **`无法判断`**（绝不把整片模式硬抄给 `post` 窗） | 双夹口与断口残端均清晰可见时按 `E3` 填；若残段已脱夹/回弹丢失位置参照则 `无法判断` | **`未夹紧`=`无法判断`**（纯断后无断前夹持证据，**禁默认填 `否`**）；`视频异常`=`否`；`爆炸性断裂`=`是`(仅 A10 且台面崩散残骸在窗内清晰可见) / `否`(普通 2 截干净残端清晰可见) / `无法判断` | **`伸长`=`无法判断`**、**`颈缩`=`无法判断`**（除非残端清晰保留可见颈缩锥且满足阈值，保守统一 `无法判断`）；`开裂`=`无法判断`（若非可见残余分支裂纹）；`界面分离`=`是`(A07 断后分层残端仍清晰张开)/`否`；`断后脱夹`=`是`(A12 脱夹形态清晰)/`否` |
| **`no_fracture`** | 全程未失贯通（A09 未全断开裂 / A13 停载） | `未断裂` | `无法判断` | `无法判断` | `否` / `否` / `否` | `伸长`/`颈缩` 按实测阈值三值；`开裂`=`是`(仅 A09 且投影裂口 $\ge 3\text{ px}$，若 `w_le_200` 下 `< 1.5 px` 转 `无法判断`) / `否`(A13)；`界面分离`=`否`；`断后脱夹`=`否` |
| **`unclamped`** | A11 未夹紧滑移/脱出 | `未断裂`（若设计为纯滑脱未断） | `无法判断` | `无法判断` | **`未夹紧`=`是`**（前提：$S_K$ 至少 2 帧能清晰看出相对滑移位移） / `否` / `否` | `伸长`=`否`(标距应变 `< 0.02` 且刻度清楚)；`颈缩`=`否`；`开裂`=`否`；`界面分离`=`否`；**`断后脱夹`=`否`**（未断裂绝不标断后脱夹） |
| **`coverage`** | A14 关键区 3D 遮挡 / 重度失焦 / 出画 | 被遮挡/失焦覆盖断裂区→**`无法判断`** | 被影响→`无法判断` | 被影响→`无法判断` | 被遮挡夹口→`无法判断` / **`视频异常`=`是`** / 被遮挡→`无法判断` | 所有被关键遮挡或重度失焦覆盖而无法辨认的叶项一律填 **`无法判断`**，不被遮挡且清晰可见的局部叶项据实填 |

> **漏帧熔断门禁**：在生成训练集前，若某条 `fracture`/`unclamped`/`no_fracture(A09)` 切片在 16f（及 8f）均匀抽帧索引 $S_K$ 上未能捕获目标动态事件（如爆炸碎片全落在相邻抽帧间隙中且无台面残骸），**直接丢弃该切片，不以错误正例污染微调数据**。

---

## §7 仓库目录结构、数据契约 Schema 与 CI 适配

### 7.1 `pipeline/` 模块目录树

```text
BlenderTensileVideo/
├── pipeline/
│   ├── __init__.py
│   ├── run_batch.py                 # 统一 CLI: plan | pilot | render | audit | package
│   ├── schema/
│   │   ├── parameters.py            # 10 类 64 项参数 dataclass + 联动/像素面积硬校验
│   │   ├── archetypes.py            # A01-A14 模板族注册表 + 11 叶字段确定性派生引擎
│   │   └── samplers.py              # build_eval_plan() + build_train_plan() (约束 Sobol)
│   ├── assets/
│   │   ├── eval_assets/             # Eval 独占: rig.py, materials.py, lighting.py (零跨池 import)
│   │   └── train_assets/            # Train 专用: palette.py, meshes.py, workbench_rig.py
│   ├── engines/
│   │   ├── blender_eval/            # EEVEE PBR: voronoi_explosive.py, mechanics_scenes.py, compositor_anomaly.py
│   │   ├── fast_raster/             # 升级 C 光栅: raster_core.c (1/z 透视校正), renderer.py
│   │   ├── blender_train/           # BLENDER_WORKBENCH + Bullet RB 补域渲染器
│   │   └── postprocess/
│   │       └── imaging.py           # 2D 投影包围盒物理 ROI 紧裁 + L3 成像退化 + 接触表
│   ├── gates/
│   │   ├── anti_leakage.py          # 6 轴防泄漏全检 (CIELAB ΔE>=15, AST, 种子/引擎互斥)
│   │   └── telemetry_audit.py       # 几何/体积/视野/解码/8f&16f 落地/首帧 SSIM/峰值 ROI 差异
│   └── export/
│       └── packager.py              # 上游源清单 manifest.json + 28 列 labels.csv + 摘要导出
└── tests/
    └── test_pipeline_schema_and_isolation.py  # 零 MP4/bpy/C 编译离线单测
```

### 7.2 关键数据契约 Schema 示例

1. **`eval_pairs.json`（严格匹配下游 `TensileAgent-Finetune/script/five_label_eval/freeze_virtual_subset.py`）**：
```json
[
  {
    "pair_id": "eval_v1_exp_cfrp_vs_snap",
    "field": "异常情况.爆炸性断裂",
    "positive_source_id": "veval_v1_exp_cfrp_pos",
    "positive_role": "fracture",
    "negative_source_id": "veval_v1_cfrp_snap_base",
    "negative_role": "fracture"
  }
]
```

2. **`datasets/train-aug-v1/telemetry_summary.jsonl`（每条源片 1 行，携带按边界绑定的 `planned_windows` 列表，1,080 行约 1.5–2.0 MB；随包移交下游并写入上游清单 SHA-256）**：
```json
{
  "id": "vtrain_v1_A10_0042",
  "archetype": "A10",
  "variant": "pos",
  "render_engine": "BLENDER_WORKBENCH",
  "seed": 100042010,
  "width": 320,
  "height": 640,
  "width_band": "w_200_400",
  "fps": 24,
  "total_frames": 312,
  "first_crack_frame": 144,
  "before_frame": 144,
  "after_frame": 145,
  "post_stop_frame": 172,
  "metrics": {
    "pre_gauge_strain": 0.011,
    "min_area_ratio": 0.985,
    "local_neck_ratio": 0.996,
    "max_grip_slip": 0.0,
    "volume_error_pct": 0.14,
    "post_window_visible_moving_vol_pct": 88.4,
    "final_floating_shards": 0,
    "min_crack_px_width": null,
    "key_occlusion_ratio": 0.0
  },
  "planned_windows": [
    {
      "window_id": "vtrain_v1_A10_0042__pre_01",
      "role": "pre",
      "start_frame": 0,
      "end_frame": 96,
      "window_metrics": {"delta_strain": 0.006, "local_neck_ratio": 0.998},
      "sampling_coverage_ok": {"8f": true, "16f": true},
      "labels": {"断裂状态": "未断裂", "断裂模式": "无法判断", "断裂位置": "无法判断", "异常情况.未夹紧": "否", "异常情况.视频异常": "否", "异常情况.爆炸性断裂": "否", "断裂现象.伸长": "否", "断裂现象.颈缩": "否", "断裂现象.开裂": "否", "断裂现象.界面分离": "否", "断裂现象.断后脱夹": "否"}
    },
    {
      "window_id": "vtrain_v1_A10_0042__fracture_01",
      "role": "fracture",
      "start_frame": 96,
      "end_frame": 192,
      "window_metrics": {"pre_load_visible_s": 2.0, "delta_strain": 0.011, "local_neck_ratio": 0.996},
      "sampling_coverage_ok": {"8f": true, "16f": true},
      "labels": {"断裂状态": "发生断裂", "断裂模式": "脆性断裂", "断裂位置": "标距内", "异常情况.未夹紧": "否", "异常情况.视频异常": "否", "异常情况.爆炸性断裂": "是", "断裂现象.伸长": "否", "断裂现象.颈缩": "否", "断裂现象.开裂": "否", "断裂现象.界面分离": "否", "断裂现象.断后脱夹": "否"}
    },
    {
      "window_id": "vtrain_v1_A10_0042__post_01",
      "role": "post",
      "start_frame": 192,
      "end_frame": 312,
      "window_metrics": {"visible_debris_on_tray": true},
      "sampling_coverage_ok": {"8f": true, "16f": true},
      "labels": {"断裂状态": "已断裂", "断裂模式": "无法判断", "断裂位置": "标距内", "异常情况.未夹紧": "无法判断", "异常情况.视频异常": "否", "异常情况.爆炸性断裂": "是", "断裂现象.伸长": "无法判断", "断裂现象.颈缩": "无法判断", "断裂现象.开裂": "无法判断", "断裂现象.界面分离": "否", "断裂现象.断后脱夹": "否"}
    }
  ]
}
```

3. **CI 与既有脚本适配（Phase 1 必改）**：
   - `pytest.ini`：`pythonpath = . generator`（确保本机与 CI 直接 `import pipeline` 和 `import export_video_labels`）；
   - `.github/workflows/pr-checks.yml`：在 `syntax-and-json-check` Job 的 `py_compile` 步骤中同时编译 `generator/**/*.py` 与 `pipeline/**/*.py`（保持 Job 名不变，自动受 `protect-main` 约束）；
   - `review/<批名>/.review-queue-ignore`：`pipeline/run_batch.py pilot` 输出首例接触表/参考包进 `review/` 时**自动生成 `.review-queue-ignore`**，确保 `python3 generator/export_video_labels.py --summary` 永远不被打断。

---

## §8 分阶段 PR 实施路线图、实测算力闸门与并发保护

每阶段严格按本仓 `AGENTS.md` 执行（独立 worktree + `work/*` 分支 + PR 门禁，**写 `datasets/` 前先跑 `gh pr list --state open` 探针并按 §一.4 开 Draft PR 占坑与建 `docs/changes/` 变更单**）：

| 阶段 | 建议分支 / PR | 核心交付物 | 实测闸门与通过标准 |
|---|---|---|---|
| **Phase 1：底座、CI 与防泄漏框架** | `work/pipeline-foundation` | `pytest.ini`、`.github/workflows/pr-checks.yml`、`pipeline/{schema,gates,export}/`、`pipeline/assets/` 离散色板表 + `tests/test_pipeline_schema_and_isolation.py` | 离线 `pytest` 全绿（含 6 轴防泄漏、AST 零跨池导入、CIELAB 全矩阵 `ΔE >= 15.0`、14 族×6 窗 11 叶字段零冲突、Eval 30+6 算术精确校验） |
| **Phase 2：独立测评批 `eval-virtual-v1`** | `work/eval-virtual-v1` | `pipeline/{assets/eval_assets,engines/blender_eval}/` → ① 先产 6 条（3 对，10–12 s）先导源片**采集真实 `render_seconds`** 并由用户人工核片；② 通过后渲染全部 36 源并按 §一.4 占坑打包 `datasets/eval-virtual-v1/` | 首帧 `SSIM >= 0.99`、断后峰值 ROI 差异过线、全部物理/解码/8f&16f 落地门禁通过、**用户逐片确认 36 源画面与接触表** |
| **Phase 3：千条训练批 14 族首例放行** | `work/train-aug-pilots` | `pipeline/{assets/train_assets,engines/{fast_raster,blender_train,postprocess}}/` → 14 个模板族首例（14 源，含 `BLENDER_WORKBENCH` 刚体爆炸实测 `render_seconds`）输出至 `review/train-aug-v1-pilot/`（自动写 `.review-queue-ignore`） | 采集光栅器与 Workbench 真实单条耗时以校准 Phase 4 排期；**用户逐族放行 14 个首例的画面、物理 ROI 裁幅与 11 叶字段派生样本** |
| **Phase 4：千条训练批满编生产与盲抽** | `work/train-aug-v1` | 按 `train_plan.json` 批量产出 1,080 长源（~860 光栅多核流式直出 + ~220 Workbench 分批 `--resume` 过夜跑）+ 全量自动门禁 + 60–100 源分层盲抽包 → 按 §一.4 占坑打包 `datasets/train-aug-v1/` | 自动门禁全绿（不达标者自动重采补齐）；**5%–10% 分层盲抽任一族错误率 `<= 2%`**；仅紧凑摘要入 Git，工作树严格干净 |
| **Phase 5：下游增量接入与 Fold 0 消融** | 下游仓分仓 PR | 在 `TensileAgent-Finetune` 落盘 `DEC-009` + 完成 §9 的 5 项增量改动 → 冻结 `eval-virtual-v1` + 跑 Fold 0 纯真实(886) vs 混合增广 SFT 消融 | `eval-dev-v1 ∩ fold_0_val` 三档真实指标 + `eval-virtual-v1` 反事实配对一致率并列汇报（绝不混算总分） |

---

## §9 下游 `TensileAgent-Finetune` 精确增量接口清单（分仓独立 PR）

经核对下游主线源码，`TensileAgent-Finetune` **已落地** `virtual.py --mode event-anchor`、`server.py --domain virtual`、`manifest_convert.py --source-type virtual`、`frames.py --profile virtual-eval-v1`、`freeze_virtual_subset.py`（8f）、`exclusions.py`（已拦截 `veval_*`）与 `score.py` `counterfactual_pairs`。因此下游仓仅需以下 **5 项精确增量**：

1. **治理前置 `docs/decisions/0009-virtual-dual-track.md`**：正式批准 `eval-virtual-v1`（独立并行诊断轨）与 `train-aug-v1`（可控比例 SFT 增广轨）双轨边界，重申不触碰 `eval-test-v1`、不与真实主榜合算总分。
2. **两阶段导入封签脚本**：上游 `BlenderTensileVideo` 干净提交后，实体 `rsync` 复制 `videos/`、`labels.csv` **以及随包元数据（Eval 批复制 `eval_pairs.json`，Train 批复制窗口级 `telemetry_summary.jsonl`）** 至 `data/virtual/<version>/`（并在清单登记对应 SHA-256），读取上游 `git_head`、`working_tree_dirty == false` 与上游 `manifest_sha256` 合并生成 `data/virtual/<version>/manifest.json`（`tensile-virtual-dataset/1`），并通过 `python3 script/checks/virtual_dataset.py --all`。
3. **扩展 `script/subvideo_generation/virtual.py` 两处能力**：
   - 在 `plan_event_windows()` 中为 `state == "无法判断"` 或 `视频异常 == "是"` 增加 `coverage` 3–5 秒窗口分支（承接 Eval A14 关键遮挡/重度失焦源片，避免抛 `VirtualError("no usable 3–5 second event window")`）；
   - 新增独立训练切片模式 `--mode train-multiwindow`（显式放行 `vtrain_*`、**直接读取移交的 `telemetry_summary.jsonl` 中的 `planned_windows` 精确 `[start_frame, end_frame)` 边界切出多个非重叠 3–5 秒窗口并绑定各自 `window_id` 与 11 叶字段标签**，稳定产出 3,200–3,800 切片且与 `veval_*` 评估模式物理隔离）。
4. **扩展 `script/five_label_eval/freeze_virtual_subset.py`**：首轮 `eval-virtual-v1` 可零修改直接走 8f 冻结；同步增加 `--num-frames {8,16}` 以支持 `video/16f` 通道的同口径冻结与可见性审计。
5. **扩展 `script/five_label_sft/build_dataset.py`**：新增 `--virtual-train-dir data/virtual/train-aug-v1 --virtual-ratio <r>`，按 `window_id` 消费经 `--mode train-multiwindow` 绑定验证的逐窗 11 叶字段标签与预抽 L3 PNG，强制断言与 `veval_*`、`fold_{k}_val`、`eval-test-v1`、`DEC-007` 交集全为 `∅`，与真实 `data/subvideo-review/reviews.json` 物理隔离。

---

## §10 给实施 Agent（ChatGPT / Codex）的执行红线与验收命令

### 10.1 8 条不可违背的实施红线
1. **绝不修改既有只读资产**：`generator/`、`datasets/video-V1/`、`review/visual-space-20261121/`、`review/phase0-eval-comparison-20261126/` 保持逐字节不动。
2. **绝不打破 6 轴防泄漏隔离**：`train_assets` / `blender_train` 禁止使用 `BLENDER_EEVEE` 或任何 PBR 节点；`eval_assets` / `blender_eval` 禁止 import 训练或历史代码；双池色板（试样/背景/夹具）必须保持 `CIELAB ΔE >= 15.0`。
3. **绝不生成 `W × H > 865,000 px` 或整图缩扁的低画幅视频**：`w_200_400` / `w_le_200` 必须经 2D 试样投影包围盒做物理 ROI 紧裁。
4. **绝不调用 `bpy.ops.object.cell_fracture` 或 `scene.node_tree`**，无头 Bullet Rigid Body 必须逐帧步进或 `ptcache.bake_all` 后再渲染/审计。
5. **绝不把中间 PNG 或数十万行逐帧 JSONL 塞进 Git 跟踪目录**，也绝不在上游伪造含自身 `git_head` 的 `tensile-virtual-dataset/1` 自指清单。
6. **绝不跳过首例人审或盲抽门禁直接打包**：Phase 2 先出 6 条 12s 实测耗时与观感；Phase 3 必须先让用户放行 14 个模板族首例；Phase 4 盲抽任一族错误率 `> 2%` 必须返工。
7. **绝不把「均匀伸长+快断」自动标成 `半脆半韧断裂`**，也绝不在纯 `post` 窗或短 `fracture` 窗里违背 `docs/label.md` 证据门槛强行填 `否` 或 `脆性断裂`。
8. **严格遵守 `AGENTS.md` Git 协作规程**：独立 worktree + `work/*` 分支 + 提交说明含“以上commit由ai生成。” + 改 `datasets/` 前先开 Draft PR 占坑 + 绝不 push 或本地合并 `main`。

### 10.2 每个 Phase 必跑验收命令

```bash
# 1. 离线单元测试与静态契约（零 MP4 / 零 bpy / 零 C 编译依赖）
uv run --with pytest --with openpyxl pytest -q

# 2. 全仓 Python 语法（generator/ + pipeline/）与 JSON 合法性检查
python3 -c '
import glob, json, py_compile
for p in sorted(glob.glob("generator/*.py") + glob.glob("pipeline/**/*.py", recursive=True)):
    py_compile.compile(p, doraise=True)
for p in sorted(glob.glob("datasets/**/*.json", recursive=True) + glob.glob("review/**/*.json", recursive=True) + glob.glob("generator/**/*.json", recursive=True)):
    json.load(open(p, encoding="utf-8"))
print("Syntax & JSON OK")
'

# 3. 6 轴防泄漏静态审计 & 既有 --summary 零破坏回归
python3 -m pipeline.gates.anti_leakage --check-plans
python3 generator/export_video_labels.py --summary

# 4. 可选：本机 Blender 5.2.1 真实冒烟测试
uv run --with pytest --with openpyxl pytest -q -m blender
```

# 双批虚拟拉伸视频统一参数化生成方案与实施蓝图（`eval-virtual-v1` + `train-aug-v1`）

> **文档定位**：面向后续实施（Codex / ChatGPT / 工程开发者）的完整工程规格与执行蓝图。基于本仓既有的 [10 类 64 项视频生成参数规范](video-generation-parameters.md)、[虚拟拉伸试验视频设计与制作流程](DESIGN.md) 与 [独立虚拟补充测评集设计方案](virtual-eval-v1-design-proposal-20261126.md)，全面对齐下游 `TensileAgent-Finetune` 最新主线 **`DEC-009`（在线因果 12+4 流式采样 + Route B 四头 Jev 线性分类 `tensile-jev-4head/1` + 源级时间轴 + 同步载荷-位移曲线）**，给出**如何在 64 项参数基础上系统性改变整体拉伸视频的物理过程、曲线特征、画面表现与标签结果**，并分阶段交付两批严格隔离的虚拟视频数据集。
>
> **状态**：方案经双仓源码核对（下游对齐 `main @ 6fcb1b2` `DEC-009`）与多轮架构审查定稿（2026-12-12），**尚未开始编码实施**；按 §8 分阶段 PR 落地，历史既有资产全程只读不动。

---

## §1 任务目标、对齐 `DEC-009` 主线与既有资产边界

### 1.1 下游最新主线（`DEC-009`）对上游虚拟视频的核心诉求

下游 `TensileAgent-Finetune` 已于 2026-12-11 通过 `docs/decisions/0009-streaming-4head-jev-route-b.md`（**`DEC-009`**）正式切换主线（原 `DEC-008` 离线五类 11 字段生成式 SFT `script/five_label_sft/` 已封存为论文 Ch3 对照组，**本方案不再围绕已封存的旧离线生成式切片链路建设**）：

- **模型主线（`script/jev_cls/schema.py`，契约 `tensile-jev-4head/1`）**：沿用 `Qwen3-VL-8B-Instruct` 视觉主干，移除生成式 `lm_head`，改为 **4 个并行分类线性头** + **2 个待虚拟集激活的禁用槽位**：
  - **Head 1 `state`（3 类 Softmax）**：`("未断裂", "发生断裂", "无法判断")`（流式起点必然连通，**不再设 `已断裂` 作为状态头目标**）；
  - **Head 2 `mode`（4 类 Softmax）**：`("韧性断裂", "半脆半韧断裂", "脆性断裂", "无法判断")`；
  - **Head 3 `site`（4 类 Softmax）**：`("标距内", "标距外非根部", "夹持根部", "无法判断")`；
  - **Head 4 `aux`（2 维独立 Sigmoid）**：`("视频异常", "界面分离")`（非复材对 `界面分离` 门控输出 `不适用`）；
  - **待激活禁用槽位 `DISABLED_SLOTS`**：`("未夹紧", "爆炸性断裂")`（真实池中分别仅 1 源，v1 输出 `disabled_insufficient_sources`，**正等待本方案新生成的两批隔离虚拟视频补齐并经后续 `DEC-010` 激活**）；
  - **前兆预警机制**：移除 `伸长/颈缩/开裂/断后脱夹` 独立分类头，但在进入可见局部颈缩期（`t >= t_necking_start`）后输出 `pre_fracture_warning`（`未断裂` + `韧性断裂` + 预测部位）。
- **采样与数据形态（`script/streaming_data/`）**：采用**「12 帧历史均匀 + 4 帧最近 2 秒 = 16 帧」严格因果流式采样**（`frame_timestamps[-1] <= t_end`，零未来帧泄漏），直接从**完整长源视频 + 源级时间轴（`SourceTimeline`）**在线派生训练/评测截点；同时 `DEC-009 §3` 明确要求新虚拟视频附带**同步载荷-位移曲线**，供多模态融合与打滑/异常判别使用。

### 1.2 两批目标虚拟视频规格总览

| 维度 | 批次 A：独立虚拟补充测评集（`datasets/eval-virtual-v1/`） | 批次 B：千条级训练增广集（`datasets/train-aug-v1/`） |
|---|---|---|
| **核心用途** | 补齐真实测评缺失的 `未夹紧`/`爆炸性断裂`/`开裂`、超稀疏类（`界面分离`/`夹持根部`/`标距外非根部`/`脆性断裂`）与 `视频异常` 的**独立并行诊断测评**，永久禁训 | 为下游 `DEC-009` 流式四头分类（及 `DEC-010` 激活槽位）提供**大规模可控增广源视频与同步曲线** |
| **源片规模与时长** | **30 条主源片**（覆盖 **12–120 秒**短/中/长三档，常规配对 `12–30 s` + 慢加载配对 `60–120 s`）+ **6 条（3 组配对）`w_200_400` 物理 ROI 退化源片** = **36 条独立源片** | **1,080 条独立长源视频**（对齐 110 条真实视频 `2.63–225.19 s` 分布，分三档：**短片 `5–20 s` 25% / 中片 `20–60 s` 30% / 长慢加载片 `60–220 s` 45%**） |
| **下游流式样本量** | 按 `12+4` 因果流式截点（`unfractured` / `pre_fracture_warning` / `fracture_event` / 异常截点）产出 **~72–108 个配对评估截点** | 每条长源在多个因果观测截点 $t_{\text{end}}$ 在线采样 12+4=16 帧（每源 3–5 截点）→ 稳定产出 **3,200–5,400+ 条流式训练样本** |
| **渲染引擎（全 Blender 硬隔离）** | **100% 独占 Blender 5.2.1 `BLENDER_EEVEE` PBR** + 透视相机（60–75 mm）+ 实验室区域光 | **100% 统一使用 Blender 5.2.1 `BLENDER_WORKBENCH`（零 PBR/EEVEE 节点）+ Bullet 刚体**（全流程纯 Blender 维护，放弃 C 光栅器，仍与 Eval 保持引擎硬隔离） |
| **采样形式** | **反事实锁参配对**：同组 `pair_id` 锁死材料/外形/夹具/机位/灯光/时长/时刻，仅翻转目标物理机制 | **分层配额 + 约束 Sobol 准随机采样**：14 个模板族内覆盖几何/力学/视角/光学/画幅变化 |
| **随包物理与真值资产** | `videos/*.mp4` + **逐源 `metadata/<id>.json`** + **同步曲线 `curves/<id>.csv`** + `streaming_timelines.jsonl` + `eval_pairs.json` + 28 列 `labels.csv` + `manifest.json` | `videos/*.mp4` + **逐源 `metadata/<id>.json`** + **同步曲线 `curves/<id>.csv`** + `streaming_timelines.jsonl` + 28 列 `labels.csv` + `manifest.json` |
| **命名空间与种子** | `veval_v1_<pair_id>_<variant>` / `veval_v1_lowres_*`；`seed ∈ [900_000_000, 999_999_999]` | `vtrain_v1_<arch>_<idx:04d>`；`seed ∈ [100_000_000, 499_999_999]` |
| **质量与验收闭环** | 自动化物理/反捷径/防泄漏门禁 + **100% 人工逐源按时间轴与 4×4 拼图核验** | **单源全链跑通验证** → **14 族首例人工放行** → 逐帧遥测硬过滤 → **5%–10%（60–100 源）分层盲抽**（任一族错误率 `> 2%` 熔断返工） |

### 1.3 既有资产只读边界与本机生产约束

1. **既有资产零侵入**：以下既有目录与历史脚本全程只读不动，新代码统一落地于 `pipeline/`，新产物落地于新版本目录：
   - `generator/`（17 个 V1 历史脚本）
   - `datasets/video-V1/`（65 条已确认整片验证数据）
   - `review/visual-space-20261121/`（58 条训练扩充前驱样片，原样冻结留档）
   - `review/phase0-eval-comparison-20261126/`（6 条 EEVEE Phase 0 对照样片与逐字节 `audit_report.json`）
2. **本机实测硬件、磁盘与长视频渲染控制**（2026-12-09 / 12-13 实测）：
   - 生产主机：Apple M4（10 核 CPU、24 GB 统一内存、可用磁盘 **203 GiB**），Blender 路径 `/Applications/Blender.app/Contents/MacOS/Blender`（**Blender 5.2.1 LTS**，内置 Python 3.13 + NumPy 2.3.4），已装 `ffmpeg`/`ffprobe`。
   - **真实时长与帧率基线**（下游 110 条真实源视频实测）：最短 `2.63 s`、最长 `225.19 s`、中位数 `48.45 s`、均值 `79.39 s`（`<20 s` 占 27.2%、`20–60 s` 占 28.2%、`60–120 s` 占 12.7%、`120–230 s` 占 31.8%）；帧率 `30 fps` 占 101 条、`25 fps` 占 9 条。
   - **长视频自适应渲染与防爆盘**：`eval-virtual-v1`（36 源）成片约 **50–120 MB**，`train-aug-v1`（1,080 源，含 60–220 秒长慢加载片）经 H.264 帧间压缩后成片约 **2.0–4.0 GB**（`*.mp4` 由 `.gitignore` 排除出 Git）。通过 §5.3 的「高动态区逐帧全渲染 + 慢加载区自适应关键帧步长 + 断后静止帧直接复用字节流送 `ffmpeg`」策略，一条 3 分钟长片仅需 Blender 真实渲染约 350–650 帧；每条完成即清理临时 PNG 帧，峰值临时盘占用 `< 2 GB`。
   - **逐源元数据合规且轻量化（遵守 `docs/DESIGN.md:83-84` 与 `generator/export_video_labels.py:409-414`）**：两批数据包均严格保留逐源 `datasets/<version>/metadata/<id>.json` 并在 `manifest.json` 逐条绑定 `metadata_path` 与 `metadata_sha256`（使任意干净检出补回 MP4 后均可直接按 `DESIGN.md` 复核单条配置、标签依据与确认范围，并兼容 `export_video_labels.py` 校验）。每份 `metadata/<id>.json` 保持紧凑摘要结构（~3–5 KB/份，1,080 份总计仅 ~4–5 MB，CI 全量 JSON 解析 `< 0.3 s`）；逐帧原始网格顶点/调试日志留在已 `.gitignore` 的 `_work/`，不入 Git。
   - **同步载荷-位移曲线存储（统一未压缩 `.csv` 格式）**：每条源片统一产出标准未压缩 `curves/<id>.csv`（按实际视频帧数 1:1 逐帧精确物理求值，由 `.gitignore` 排除大体积曲线 CSV 进 Git 以防仓库膨胀，实体随包 `rsync` 同步并在 `manifest.json` 绑定 `curve_path` 与 `curve_sha256`，确保干净工作树无未跟踪残留且下游零压缩后缀歧义）。
3. **像素上限与两阶段封签红线**：
   - 原生分辨率统一守卫 **`W × H <= 865,000 px`**（兼顾下游 `cub20` A40 实时延迟、24 GB 4090 显存预算与历史 16f 上限；如 `960×720=691,200`、`900×900=810,000`、`1024×576=589,824`；**禁止生成 `1280×720=921,600`**）。注：`DEC-009` 下三画幅已退出论文主叙事，但保留物理 ROI 多尺度覆盖作为内部延迟/鲁棒性诊断维度。
   - 严格遵循两阶段清单封签：上游仅产出源清单 `datasets/<version>/manifest.json` 并干净提交 Git；下游实体 `rsync` 复制后再由导入脚本写入已提交的上游 `git_head`、`working_tree_dirty == false` 与 `upstream.manifest_sha256`，避免自指哈希死锁。

---

## §2 核心机制：64 项参数如何系统性改变拉伸视频、同步曲线与标签结果

直接对 [docs/video-generation-parameters.md](video-generation-parameters.md) 中的 10 类 64 项参数做自由笛卡尔积，会产生大量违背材料力学或标签自相矛盾的废片（例如「陶瓷 + 大颈缩」、「未呈现破坏 + 夹口根部」）。

本方案将 64 项参数按因果依赖拆分为 **3 个正交层**，每改动任意一项参数，都通过明确的数学方程、同步载荷-位移曲线公式与渲染接口转化为**可测量、可追溯的三维几何、力学曲线、画面表现与时间轴真值变化**：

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

    L1 -->|"决定网格拓扑构造器、\n破坏求解器与曲线形态族"| M["3D 求值网格 + 逐帧姿态\n+ 同步载荷-位移曲线\n+ 2D 试样包围盒 + 逐帧遥测"]
    L2 -->|"驱动一维材料坐标积分、\n局部颈缩、刚体脉冲与曲线拐点"| M
    M -->|"2D 包围盒物理 ROI 紧裁\n+ 5.x Compositor / FFmpeg 退化"| OUT["最终 MP4 + curves/<id>.csv\n+ streaming_timelines.jsonl\n+ metadata/<id>.json + 28 列 labels.csv"]
    L3 --> OUT
```

### 2.1 数学内核：参数如何同步驱动三维形变与载荷-位移曲线

参考本仓连续材料坐标建模范式（`review/visual-space-20261121/replay/expansion_mesh.py:97-120`），所有形变在初始一维材料坐标 $s \in [-L_{\text{end}}, +L_{\text{end}}]$（标距 $[-L_g/2, +L_g/2]$、自由段 $[-L_{\text{grip}}, +L_{\text{grip}}]$、嵌入夹持段 $|s| \in [L_{\text{grip}}, L_{\text{end}}]$）上统一求值，并与无量纲同步载荷-位移曲线 $F_{\text{norm}}(f) \in [0, 1]$ 强耦合：

1. **应变场、局部颈缩与加载行程联动（`D1`–`D6` × `B3`–`B6` × `C3`–`C5`）**：
   - 平滑自由段遮罩 $m_{\text{free}}(s) \in [0, 1]$ 在嵌入段 $|s| \ge L_{\text{grip}}$ 严格为 `0`（保证正常夹持端零变形）；
   - 局部轴向工程应变分布（由加载进度 $p(f) \in [0, 1]$ 驱动）：
     $$\varepsilon(s, f) = m_{\text{free}}(s) \cdot \left[\varepsilon_{\text{uni}} \cdot p(f) + A_{\text{neck}} \cdot w_{\text{neck}}(p(f)) \cdot \exp\!\left(-\frac{(s - z_0)^2}{2\sigma_{\text{neck}}^2}\right)\right]$$
   - 轴向总伸长量通过材料坐标积分得到 $U_{\text{jaw}}(f) = \int_{-L_{\text{end}}}^{+L_{\text{end}}} \varepsilon(\xi, f)\,d\xi$；为兼容 `C5` 三种动静端配置，试样世界轴向位移场须叠加上下夹具刚体平移项 $U_{\text{low}}(f)$：
     $$u_z(s, f) = U_{\text{low}}(f) + \int_{-L_{\text{end}}}^{s} \varepsilon(\xi, f)\,d\xi$$
     其中「下定上动」取 $U_{\text{low}}=0, U_{\text{high}}=+U_{\text{jaw}}$，「上定下动」取 $U_{\text{low}}=-U_{\text{jaw}}, U_{\text{high}}=0$，「双向对拉」取 $U_{\text{low}}=-U_{\text{jaw}}/2, U_{\text{high}}=+U_{\text{jaw}}/2$，总夹具行程统一按两端位移差 $U_{\text{high}}(f) - U_{\text{low}}(f)$ 记录，保证三种模式下两端正常夹持接触误差均 `< 1e-4`；
   - 横截面按局部体积守恒近似耦合收缩：$x' = x_0(1+\varepsilon)^{-\nu_w}$、$y' = y_0(1+\varepsilon)^{-\nu_h}$（$\nu_w + \nu_h \approx 1$）；
   - **局部相对颈缩比定义（防均匀大伸长误判颈缩）**：在每一帧 $f$ 上计算标距最小完整截面积与同一帧非颈缩参考截面积之比：
     $$\text{local\_neck\_ratio}(f) = \frac{A_{\min}(f)}{A_{\text{gauge\_ref}}(f)}$$
     - 均匀大伸长高分子（A03 / A13 伸长停载）即使 $\varepsilon_{\text{uni}}=0.25$ 使 $A_{\min}/A_0 = 0.80$，因全标距同步缩小，$\text{local\_neck\_ratio}(f) \approx 1.00$，**绝不触发颈缩**；
     - 仅当 `D3 == 局部集中` 且 $\text{local\_neck\_ratio}(f)$ 首次跌破 `0.85` 时，记录权威前兆时间点 **`t_necking_start`**（供下游 `DEC-009` 触发 `pre_fracture_warning`）！

2. **同步归一化载荷-位移曲线耦合机制（满足 `DEC-009 §3`）**：
   每帧同步生成 `curves/<id>.csv` 中的 `nominal_load_norm` $\in [0, 1]$ 与 `jaw_displacement`（无量纲定性归一化曲线，不冒充标定后的真实 MPa/kN 试验机读数，但与画面物理事件逐帧精确同步）：
   - **延性颈缩（A01）**：弹性线性爬升 → 屈服平滑转折 → 达到峰值载荷 `1.0`（对应 `t_necking_start` 前后）→ 颈缩软化平滑下降 → `t_frac_post` 陡降归零；
   - **脆性突断（A02/A04/A06/A08）**：近线性陡升至峰值 `1.0` → `t_frac_post` 在 1–2 帧内垂直跌落至 `0.0`；
   - **大伸长高分子（A03）**：非线性弹性/超弹性爬升 → 断裂瞬间跌落归零；
   - **层间界面分离（A07）**：爬升过程中在 `delamination_start_sec` 出现显著阶梯状小跌落（sawtooth drop `0.10–0.25`）并短暂重承载 → 最终断裂归零；
   - **局部开裂仍连接（A09 `pos`）**：在 `crack_start_sec` 处斜率显著折减并伴小幅掉载，但因中央材料桥仍连通，末态保持非零残余载荷（反例表面划痕保持单调平滑上升无拐点）；
   - **爆炸性断裂（A10 `pos`）**：高储能近线性急升至极限峰值 `1.0` → `explosive_start_sec` 单帧瞬断归零并伴极短高频卸载振铃；
   - **未夹紧滑移/脱出（A11 `pos`）**：**视觉与曲线强互补的关键场景**——`jaw_displacement` 持续单调递增，但自 `unclamped_start_sec` 起载荷无法继续攀升，呈现**平台粘滑锯齿抖动（stick-slip oscillation）或提前平滑卸载跌回低值/零**，而同外观有效夹持反例（A11 `neg`）载荷随位移持续正常攀升；
   - **断后脱夹（A12）**：断前曲线正常加载上升，断裂帧正常骤降归零，断后脱夹发生在载荷已归零之后（与 `A11 未夹紧` 在曲线和画面上双重正交解耦）；
   - **停载保持（A13）**：加载到目标行程后载荷进入恒定/轻微松弛平台，不归零。

3. **破坏拓扑切换与 L3 物理 ROI 退化对结果的影响**：
   - `E1`–`E11` 与 `C6` 决定网格拓扑（单实体 / 4–8 层独立厚度铺层 / 两侧裂口+中央桥 / 纯 NumPy+`bmesh.ops.bisect_plane` 15–35 块 3D Voronoi 凸多面体 + Bullet 刚体）；
   - `H1`–`H6` 驱动相机视角/倾角并同步输出逐帧 2D 试样投影包围盒；`J1`–`J8` 基于 2D 包围盒执行物理 ROI 紧裁（绝不整图缩扁）与光学退化，其中关键区遮挡 / 重度失焦 / 关键区出画（`A14 pos`）直接写入 `video_anomaly_spans` 并在下游 `derive_streaming_target()` 中触发 `head_aux[0]=1` 与受影响状态转 `无法判断`。

---

### 2.2 全量 64 项参数工程映射表（A1–J8 逐项覆盖）

实施 `pipeline/schema/parameters.py` 时，以下 **64 项参数全部必须具名落入 Schema**（L1 18 项 + L2 38 项 + L3 8 项 = 64 项）：

#### A. 材料与结构（4 项，全属 L1）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作与曲线结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **A1** | `material.family` | L1 | `enum(金属, 高分子, 复材, 陶瓷)`（映射下游 `MATERIALS`：`陶瓷→其他(无机非)`） | 决定所属物理行为族、曲线刚度特征、`is_composite` 门控与着色基类 | 强绑定 `A2`/`A3`/`E2` | Eval 跨四类配对；Train 按 14 族配额覆盖 |
| **A2** | `material.grade_name` | L1 | `str`（独立合成设定名，如 `cfrp_ud_0deg`） | 写入逐源 `metadata/<id>.json` 与表面微观纹理组（不绑定唯一色值） | 必须与 `A1` 一致，禁止绑定真实源 | Eval/Train 使用独立命名集合 |
| **A3** | `material.structure` | L1 | `enum(均质, 层合, 编织, 纤维束)` | **切换网格拓扑**：均质单实体 / 4–8 层显式叠合 / 编织法线 / 多股并行子束 | `层合` 用于 A07；`纤维束` 用于毛束反例 | 按模板族固定或族内枚举 |
| **A4** | `material.fiber_orientation` | L1 | `enum(平行, 斜交, 垂直, 不适用)` | 改变复材纹理方向、Voronoi 各向异性拉伸轴与斜裂纹倾角 | 仅复材适用，联动 `E6`/`A3` | Eval A07/A10 锁 `平行`；Train 覆盖 `平行`/`斜交` |

#### B. 试样几何（7 项：B1/B2/B7 属 L1，B3–B6 属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **B1** | `geometry.profile` | L1 | `enum(圆棒, 平板, 狗骨, 窄条, 薄膜, 纤维束, 薄壁管)` | 改变整体轮廓、过渡肩部与画面长宽比例 | 强绑定 `B2` 与 `C2` 夹具适配 | 按模板族限定合法集合 |
| **B2** | `geometry.section` | L1 | `enum(圆形, 矩形, 薄片, 圆管, 纤维束)` | 改变截面顶点环构造、断面视觉形态与收缩公式（各向同性 vs 宽厚指数） | 联动 `B4`/`B5`/`D4` | 随 `B1` 确定 |
| **B3** | `geometry.free_length` | L2 | `float`（基准 `0.85–1.20×`） | 改变上下夹口间可见自由段长度、标距占比与总行程 | 联动 `B6`/`C3`/`H4` 防出画 | Eval 同组锁定；Train Sobol 连续采样 |
| **B4** | `geometry.width_or_diameter` | L2 | `float`（基准 `0.75–1.30×`） | 改变试样横向像素宽，影响颈缩与裂纹开口可见性 | 联动夹具开口 `C2` 与 ROI 裁框（投影宽 `>= 18 px`） | Eval 锁定；Train Sobol 采样 |
| **B5** | `geometry.thickness` | L2 | `float \| None`（圆截面为 `None`） | 改变侧面厚度视觉、层合板单层厚度与 3D 裂口深度阴影 | 联动 `B2`/`A3`/`E10` | 平板/条带/薄膜采样，圆棒留空 |
| **B6** | `geometry.gauge_span` | L2 | `tuple[float, float]`（初始材料坐标区间） | 划定模拟标距边界，决定 `E3`（标距内 vs 标距外）与标距线 `I7` 位置 | 与 `B3`/`C3` 协调，绝不越过夹唇 | 显式写入遥测，不冒充真实实验标距 |
| **B7** | `geometry.feature` | L1 | `enum(无特征, 过渡肩, 单侧缺口, 双侧缺口, 中心孔)` | 网格真实建模过渡肩、缺口或圆孔，引导应力集中与开裂位置 | 有缺口时 `E4` 必须对齐缺口中心 | A09 金属板用缺口；Train 按族可选 |

#### C. 设备与夹持（6 项：C1/C2/C6 属 L1，C3–C5 属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作与曲线结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **C1** | `fixture.machine_type` | L1 | `enum(门式机架, 单柱装置, 仅夹具与传力杆)` | 改变背景结构复杂度、立柱与下横梁接料台是否入画 | Eval 独占双柱伺服机架+接料台；Train 用独立机架族 | 严格双池分资产 |
| **C2** | `fixture.grip_type` | L1 | `enum(液压锯齿楔形, 开槽筒夹, 旧双楔, 螺栓压板, 气动平口, 灌封端套, 分瓣承肩座)` | 改变夹头几何造型、夹唇线条与端面接触形态 | Eval 独占 `液压锯齿楔形`；Train 用其余 6 种 | 6 轴资产隔离核心项 |
| **C3** | `fixture.embed_length` | L2 | `float`（基准 `0.80–1.25×`） | 改变夹具包裹试样端部长度与 `A11` 滑出所需行程 | 正常夹持须保证末帧仍有正嵌入量 | Eval 锁定；Train Sobol 采样 |
| **C4** | `fixture.load_axis` | L2 | `enum(竖直, 水平, 倾斜)` | 改变加载方向与重力方向相对关系（影响 Bullet 刚体落台方向） | 含重力刚体（A10/A12）优先竖直或记录重力投影 | Eval 竖直为主；Train 覆盖竖/水/倾角 |
| **C5** | `fixture.motion_mode` | L2 | `enum(下定上动, 上定下动, 双向对拉)` | 改变画面中动/静夹具端分配及相机跟踪中心 | 必须与 `D1`/`F1` 行程一致 | Eval 下定上动为主；Train 覆盖三种 |
| **C6** | `fixture.clamp_state` | L1 | `enum(正常, 未夹紧)` | **`未夹紧` 切入夹具/试样解耦滑移求解器，并使同步曲线进入粘滑平台/锯齿掉载** | 强绑定 `A11`，与 `A12`（断后脱夹）正交 | Eval 正负成对；Train 按 A11 配额 |

#### D. 加载与变形（6 项，全属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作与曲线结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **D1** | `loading.displacement_profile` | L2 | `enum(近似匀速, 缓起加速, 分段停载)` | 改变加载端速度曲线、变形节奏与 12+4 采样帧间位移差 | 联动 `G2`–`G4`、`F1` 与 `curves/<id>.csv` | Eval 锁定同曲线；Train 多曲线采样 |
| **D2** | `loading.stretch_factor` | L2 | `float`（脆性 `0.005–0.03`；韧性 `0.08–0.55`） | 改变试样可见轴向伸长幅度与曲线伸长段宽度 | 联动夹具位移、构图取景 `H4` 防出画 | Eval 反例对齐；Train 族内连续采样 |
| **D3** | `loading.strain_distribution` | L2 | `enum(均匀, 局部集中)` | 控制变形全标距均匀拉长还是局部集中；决定是否允许触发 `t_necking_start` | 均匀分布强制 `t_necking_start = None` | A01/A13(颈缩)用局部集中，A03 严格用均匀 |
| **D4** | `loading.neck_amplitude` | L2 | `float`（无颈缩 `0.0`；韧断 `0.6–3.5`） | 改变 `local_neck_ratio`、收腰深浅、峰值后曲线软化斜率与 `t_necking_start` 出现时刻 | 仅延性模板适用；体积近似守恒校验 | Eval A01 清晰颈缩；Train 连续覆盖弱/中/强 |
| **D5** | `loading.neck_sigma` | L2 | `float`（标距宽的 `0.12–0.35`） | 改变颈缩过渡区轴向宽窄（尖锐收腰 vs 宽缓收腰） | 须完整落入自由段，不得侵占夹口 | 随 `D4 > 0` 联动采样 |
| **D6** | `loading.neck_center` | L2 | `float`（材料坐标） | 移动颈缩发生的轴向位置 | **强制等于 `E4` 断裂中心**，不得越出 `E3` | 联动 `E3`/`E4` |

#### E. 破坏与断裂（11 项：E1–E3/E5–E8/E11 属 L1，E4/E9–E10 属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作与曲线结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **E1** | `fracture.outcome` | L1 | `enum(未呈现破坏, 局部破坏但仍连接, 完全断裂)` | **最顶层结果开关**：决定 `source_state`、曲线是否跌零与连通性 | 决定 `t_frac_pre`/`t_frac_post` 是否存在 | Eval/Train 全覆盖三态 |
| **E2** | `fracture.mechanism` | L1 | `enum(韧性断裂, 脆性断裂, 半脆半韧断裂, 界面脱粘, 爆炸性断裂, 不适用)` | 切换断裂求解器、Voronoi 碎裂、层间剥离或颈缩分离及曲线卸载形态 | 严禁违背 `A1`/`D4`；上游整片与下游流式 `authoritative_mode` 按 §6.1 双轨落盘（`DESIGN.md:77` vs `label.md:42`） | Eval 按缺口全覆；Train 按 14 族配额 |
| **E3** | `fracture.site_class` | L1 | `enum(标距内, 标距外非根部, 夹口根部, 不适用)` | 限定断裂带落于标距中段(`0.35–0.65L`)、偏端(`0.10–0.22L`)或齐根(`0–0.05L`) | 上游 `metadata` 保留原词 `夹口根部`，导出 `labels.csv` 与 `streaming_timelines.jsonl` 的 `authoritative_site` 时**必须复用 `generator/export_video_labels.py:251-259` 映射 `夹口根部 → 夹持根部`**（防下游静默退化为 `无法判断`） | Eval A05 同材料三位置对照；Train 三类均衡 |
| **E4** | `fracture.site_coord` | L2 | `float`（初始材料坐标） | 精确移动整个破坏区上下位置，校验整区两端均不越过 `E3` 边界 | 联动 `D6`/`B6`/`C3` | 在 `E3` 合法区间内采样 |
| **E5** | `fracture.crack_init_count` | L1 | `enum(一处, 双侧, 多处, 不适用)` | 决定单侧边裂、双侧对向开裂（A09）、多裂纹分叉（A10 爆炸正例）或单裂脆断（A10 同族难负例） | 联动 `E1`/`A09`/`A10`/`variant`：**仅 A10 爆炸正例（`variant=="pos"`）强制 `多处`**；A10 难负例（如 `veval_v1_exp_cer_single` 单裂负例与 Train 35 源难负例）允许 `一处`/`双侧` 且 `free_shard_count == 0` | A09 覆盖单/双侧；A10 爆炸正例强制多处、A10 难负例允许一处/双侧 |
| **E6** | `fracture.crack_angle_deg` | L1 | `float`（横向 `0°±8°`；斜裂 `20°–50°`） | 改变断口倾角与裂纹扩展方向 | 联动 `A4`/`E7` | Eval 锁定；Train 连续覆盖横/斜裂 |
| **E7** | `fracture.surface_morphology` | L1 | `enum(较平直, 曲折锯齿, 参差纤维, 碎裂多面体)` | 改变断口三维几何起伏与断面光照阴影细节 | 与 `E2`/`A3` 匹配 | 陶瓷平直/微折、金属杯锥/锯齿、复材参差 |
| **E8** | `fracture.progression_frames` | L1 | `int \| None`（仅完全断裂源非空：突发 `1–2 帧`、渐进 `10–45 帧`；未断裂源置 `None`） | 改变首次开裂到最终失贯通的跨帧时长 | **条件约束**：当 `E1 == 完全断裂` 时强制 `G3`、`G4`、`E8` **三者均非空**（若含 `G4`/`E8` 但漏填 `G3` 必须报错拒收，不得跳过校验），并校验 `G3 <= G4` 且 `round((G4 - G3) * fps) == E8`（对 6 位小数解码时间表允许 `abs((G4 - G3) - E8/fps) <= 1e-5`）；未断裂源（A09 局部开裂、A11 滑移、A13 停载，`E1 != 完全断裂` 且 `G4 == None`）强制 `E8 == None` 并跳过帧差比较 | Eval 仅在双方均完全断裂且无需区分脆/韧扩展快慢的配对中同组锁定（M2 跨结局配对如 A11 vs A12 及 M4 脆/韧对照不跨源锁 `E8`，各源独立校验）；Train 覆盖突发与渐进（未断裂正例置 `None`） |
| **E9** | `fracture.debond_length` | L2 | `float`（基准 `0.75–1.30×`） | 改变 A07 层合板界面分离沿轴向扩展长度 | 不得越出自由段与夹口边界 | 仅 A07 采样 |
| **E10** | `fracture.debond_opening` | L2 | `float`（基准 `0.75–1.35×`） | 改变 A07 相邻铺层法向张开间距与视觉可辨度 | 硬守投影间距 `>= 3 px` 且零穿模 | 仅 A07 采样 |
| **E11** | `fracture.event_order` | L1 | `enum(同时开始, 分层先于断裂, 开裂后断裂, 不适用)` | 决定 `delamination_start_sec` / `crack_start_sec` 与 `t_frac_post` 的先后关系及曲线阶梯降时刻 | A07/A09 按此写入源时间轴 | Train 覆盖同时与先后两种 |

#### F. 断后状态（4 项，全属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **F1** | `post.machine_stop_rule` | L2 | `enum(断后即停, 延迟续行停止, 全程不停)` | 决定断裂后动夹具是否继续张开拉大断口间隙 | 联动 `C5`/`G4`/`G5` | Eval 断后即停或短续行；Train 覆盖三种 |
| **F2** | `post.free_shard_count` | L2 | `int`（常规 `0`；爆炸 `15–35`） | 决定标距切割出的独立自由碎片数量（A10 `pos` 含 1–2 个合并大残段） | 非爆炸/负例强制 `0`；爆炸 `pos` 体积误差 `<1%` | Eval A10 `pos` 18–28 块；Train 15–35 块 |
| **F3** | `post.free_segment_motion` | L2 | `enum(静止, 弹性回缩摆动, 残段脱夹滑落, 刚体多向崩散)` | 决定断后自由端动作形态（区分常规断裂、A12 断后脱夹与 A10 爆炸） | 刚体必须逐帧步进烘焙，严禁悬空停滞 | 按模板族绑定 |
| **F4** | `post.motion_damping` | L2 | `float`（衰减时间 `0.3–1.8 s`） | 控制回缩摆动停止速度与碎片落台静置节奏 | 联动 `G5` 断后时长 | Eval 锁 0.4–1.0s；Train 连续采样 |

#### G. 视频时间轴（5 项，全属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作与流式采样结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **G1** | `timeline.duration_s` | L2 | `float`（Eval `12–120 s`；Train `5–220 s` 三档对齐真实分布） | 决定源视频总长度与 12+4 M-RoPE 长时间戳跨度覆盖 | 严格保证 `total_frames = round(G1 * J3)`；长慢加载片启用 §5.3 自适应关键帧渲染 | Eval 常规 `12–30 s` + 慢加载 `60–120 s`；Train `5–20s`(25%) / `20–60s`(30%) / `60–220s`(45%) |
| **G2** | `timeline.load_start_s` | L2 | `float`（`G1 >= 8.0 s` 取 `0.2–3.0 s` 或 `0.0` 预加载；`5.0 <= G1 < 8.0 s` 极短片收窄至 `[0.0, 1.0 s]`） | 控制加载起始前静态基准帧时长与曲线零载起跑段 | 若 `G3` 非空则 `G2 < G3`；若 `G3` 为空（A13 纯停载）则 `G2 < G1` | Eval 锁 `0.5–1.5 s`；Train 覆盖片中起载与预载 |
| **G3** | `timeline.first_crack_s` | L2 | `float \| None` | 首次出现几何裂口/滑移/分层起始的模拟时刻 | **条件比较**：若 `G3` 非空须满足 `G2 < G3 < G1`；**仅当 `G3` 与 `G4` 同时非空时**校验 `G3 <= G4`（A09 开裂不贯通与 A11 滑移不贯通均允许 `G3 != None` 且 `G4 == None`）；写入 `SourceTimeline` | Eval 仅在配对双方均有对应起始事件且同模式时同组锁定（M2 跨结局配对、A09 划痕对照及 M4 脆/韧对照不跨源锁 `G3`，各源独立校验）；Train 随机落在中后段 |
| **G4** | `timeline.final_separation_s` | L2 | `float \| None`（仅完全断裂源非空，落 `[0.45*G1, min(0.85*G1, G1 - post_min)]`，其中 `post_min = 3.2 s` 当 `G1 >= 8.0 s`、极短片 `5.0 <= G1 < 8.0 s` 取 `post_min = 2.0 s`） | 最终失去贯通的权威事件时刻，直接确定 `fracture_frame_pre/post` 与 `t_frac_pre/post` | 未断裂源（A09 未贯通、A11、A13）强制 `G4 == None`；完全断裂源须满足 `0.45*G1 <= G4 <= min(0.85*G1, G1 - post_min)`（在 `5.0 s` 与 `8.0 s` 处区间宽度分别为 `0.75 s` 与 `1.20 s`，全时长 `[5.0, 220.0]` 恒非空） | Eval（均 `>= 12 s`，`post_min=3.2 s`）仅在配对双方均发生完全断裂（`E1 == 完全断裂`）时同组锁定；M2 等跨结局配对（如 `veval_v1_slip_poly_pos` vs `veval_v1_degrip_poly_pos`）仅锁共同实验条件与观测截点，各源独立校验 `G4`/`E8`；Train 覆盖早/中/晚断（含慢加载末段断裂） |
| **G5** | `timeline.post_observe_s` | L2 | `float \| None`（**仅完全断裂源计算 `G1 - G4`**，`>= post_min`，即 `G1 >= 8.0 s` 须 `>= 3.2 s`、`5.0 <= G1 < 8.0 s` 须 `>= 2.0 s`） | 保证断后残骸/脱夹/回缩落入最近 2 秒 4 帧高频观测窗 | **仅当 `G4` 非空时**计算 `G5 = G1 - G4 >= post_min`；未断裂且 `G3` 非空源（A09/A11）改为校验事件后观察期 `G1 - G3 >= post_min`；静止后零渲染复用末帧 | 随 `G1`/`G3`/`G4` 条件计算并单测覆盖 `G1=5.0/8.0/60.0 s` 及 A09/A11/全断三例 |

#### H. 拍摄构图（6 项，全属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **H1** | `camera.azimuth_deg` | L2 | `float`（正面 `0°`；斜角 `±8°..±35°`） | 改变三维侧视感、夹具厚度与裂纹深度可见度 | 禁止遮挡夹口与断口 | Eval 锁 `±12°` 内；Train 覆盖 `±35°` |
| **H2** | `camera.elevation_deg` | L2 | `float`（平视 `0°`；俯仰 `±5°..±18°`） | 改变下横梁接料台可见面积与夹唇遮挡关系 | 爆炸族微俯视（`+6°..+14°`）保接料台可见 | Eval 锁定；Train 连续采样 |
| **H3** | `camera.roll_deg` | L2 | `float`（Eval `0°`；Train `0°` 或 `±20°/±45°/±70°`） | 倾斜加载轴在画面中的呈现角度，消除竖直构图过拟合 | 单条视频内恒定 | Eval 0°；Train 约 25% 施加倾角 |
| **H4** | `camera.framing` | L2 | `enum(完整机架, 两端夹具与试样, 紧景试样)` | 决定试样占画面像素比例与上下文（机架/接料台）可见性 | Eval 爆炸用完整机架含接料台；Train 覆盖三档 | 同步输出 2D 试样包围盒供 L3 裁剪 |
| **H5** | `camera.offset_xy` | L2 | `tuple[float, float]`（居中 `±12%`；出画异常 `>35%`） | 偏移试样在画框中的位置；过大偏移构造 A14 关键区出画异常 | 常规样本硬守试样与双夹口全程在画内（`key_roi_in_frame_ratio == 1.0`）；A14 出画正例按逐帧关键区 2D 投影包围盒与画框交集判定（`<= 0.35`）并写入精确 `video_anomaly_spans` | Eval 居中；Train 轻微抖动、A14 故意偏移 |
| **H6** | `camera.projection` | L2 | `enum(正交, 透视)` + `lens_mm` | 透视产生真实纵深；正交保留等比例视图 | **Eval 锁 `PERSP 60–75mm`**；Train 混用正交与 `35–45/100mm` | 6 轴隔离项，均由 Blender 原生相机精确渲染 |

#### I. 外观与场景（7 项，全属 L2）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **I1** | `appearance.render_style` | L2 | `enum(blender_workbench, blender_eevee_pbr)` | **全 Blender 生态内的引擎硬隔离开关** | **Eval 锁 `blender_eevee_pbr`；Train 锁 `blender_workbench`** | 引擎硬隔离核心开关 |
| **I2** | `appearance.specimen_hex` | L2 | `str`（`#RRGGBB` 离散白名单） | 改变试样基色，解耦颜色与材料/异常类别的伪相关 | Eval 全色表距 Train+`visual-space` 34 色 `ΔE >= 15.0` | 同组反事实配对强制同色 |
| **I3** | `appearance.surface_finish` | L2 | `enum(拉丝金属, 哑光陶瓷, 编织碳纤, 丝光高分子, 粗糙磨砂, 半透明)` | 改变高光粗糙度、各向异性反射与表面法线纹理 | 联动 `I6` 光照防止过曝吞没裂纹 | Eval 用 PBR 节点；Train 用顶点/程序着色 |
| **I4** | `appearance.fixture_hex` | L2 | `str`（`#RRGGBB` 离散白名单） | 改变夹具与机架涂装色，拉开试样与夹具对比度 | 同样纳入双池 `ΔE >= 15.0` 防泄漏校验 | 双池独立离散表 |
| **I5** | `appearance.background_type` | L2 | `enum(纯色板, 渐变灰, 简化工业墙, 实验室光学台)` + `bg_hex` | 改变背景视觉复杂度，避免背景与标签捷径 | 背景色纳入 `ΔE >= 15.0`；试样-背景对比度 `>= 12 ΔE` | Eval 实验室背景；Train 纯色/渐变/简化墙 |
| **I6** | `appearance.lighting_preset` | L2 | `enum(正面柔光, 侧逆轮廓光, 三点实验室光, 强顶光)` | 改变断面/裂纹沟槽阴影对比度与金属反光特征 | 渲染后检查 0 黑帧且断口不过曝 | Eval 三点实验室光；Train 多光照随机 |
| **I7** | `appearance.markers` | L2 | `enum(无, 标距横线, 夹口参考刻度, 散斑纹理, 假引伸计臂)` | 为 `A11` 提供清晰夹口滑移参照刻度，为 `A14` 提供前景遮挡物 | 标距线与 `B6` 同步随材料坐标运动 | A11 必带夹口刻度；Train 随机加散斑/标距线 |

#### J. 成像与画质（8 项，全属 L3）
| 编号 | Schema 字段名 | 层级 | 数据类型 / 合法范围 | 如何改变视频制作结果 | 联动项与守卫 | Eval / Train 采样策略 |
|---|---|---|---|---|---|---|
| **J1** | `imaging.aspect_and_band` | L3 | `enum(w_gt_400, w_200_400, w_le_200)` + 裁幅比例 | **以 2D 试样投影包围盒做物理 ROI 紧裁**，覆盖多尺度与推理延迟诊断 | 严禁全景整图缩扁；低宽档保试样有效像素宽 | Eval 主 `w_gt_400` + 6 源 `w_200_400`；Train 覆盖三档（50%/30%/20%） |
| **J2** | `imaging.resolution` | L3 | `tuple[int, int]`（如 `960×720`, `900×900`, `320×640`, `180×540`） | 决定成片像素尺寸与细微裂纹/碎片的像素解析度 | **全局硬红线：`W × H <= 865,000 px`**（禁 `1280×720`） | 严格随 `J1` 派生并受像素面积守卫校验 |
| **J3** | `imaging.fps` | L3 | `enum(25, 30)`（对齐真实 110 条 `101×30 + 9×25`） | 决定恒定播放帧率；所有事件时刻按帧索引查实际编码后 FFprobe `best_effort_timestamp_time` 表 | 与 `G1`–`G5` 和 `curves/<id>.csv` 行数 1:1 绑定 | Eval 锁 `30 fps`；Train 约 90% `30 fps` + 10% `25 fps` |
| **J4** | `imaging.substeps_per_frame` | L3 | `int`（常规 `1`；刚体/运动模糊 `4–8`） | 决定物理刚体步进精度与 EEVEE 运动模糊子采样平滑度 | 仅记入仿真元数据，不冒充相机真实帧率 | A10 刚体固定 `substeps >= 6` |
| **J5** | `imaging.motion_blur_shutter` | L3 | `float`（`0.0` 无；`0.35–0.50` 高速；`>=0.9` 异常模糊） | 为高速爆炸碎片增加自然拖影；极端值用于 A14 异常 | EEVEE 原生快门 / FFmpeg `tmix` | Eval A10 用 `0.40`；Train 按族分级 |
| **J6** | `imaging.defocus_radius` | L3 | `float`（`0.0` 清晰；`1–2 px` 轻景深；`>=12 px` 重度失焦） | 经 Blender 5.x Compositor 改变对焦清晰度 | `>=12 px` 仅用于 A14 `pos` 并写入 `video_anomaly_spans` | Eval A14 重度失焦对照；Train 少量轻景深 |
| **J7** | `imaging.crf_and_noise` | L3 | `crf ∈ [16, 34]`, `noise_sigma ∈ [0, 14]` | 模拟实验室监控/手机拍摄的压缩块效应与传感器颗粒 | 常规样片 `crf <= 26` 防抹平细裂纹 | Eval `crf=18` 干净；Train 连续覆盖干净至中度压缩 |
| **J8** | `imaging.occlusion` | L3 | `enum(无, 非关键角落遮挡, 关键断口遮挡, 关键夹口遮挡)` | 叠加 3D 前景物体或 2D 遮挡块，直接决定 `video_anomaly_spans` | 非关键遮挡覆盖目标区 `== 0%`；关键遮挡 `>= 65%` | Eval A14 严格三联对照；Train 少量非关键增强泛化 |

---

## §3 14 个行为模板族（`A01`–`A14`）详细规格与精确配额

### 3.1 模板族几何、曲线与按变体分支的自动硬门禁表

| 族 | 名称 | 核心几何、运动与同步曲线构造 | 关键自动门禁阈值（**按 `variant` 分支，失败自动丢弃重采**） | Eval 主源 (30) | Train 配额 (1,080) | Train 时长档分配（短 / 中 / 长慢加载） |
|---|---|---|---|---:|---:|---|
| **A01** | `metal_ductile_neck` | 圆棒/平板，先均匀伸长再局部高斯颈缩，断面锯齿/杯锥分离；曲线峰值后软化再归零 | `local_neck_ratio ∈ [0.35, 0.78]`（局部相对收缩）；`t_necking_start < t_frac_pre`；`max_grip_slip < 1e-4`；断后彻底分离 | 1 | 110 | 20 / 35 / 55 |
| **A02** | `metal_brittle_snap` | 圆棒/窄板，断前应变 `< 3%`，整截面 1–2 帧快速分离；曲线近线性陡升垂直跌零 | `pre_strain < 0.03`；`local_neck_ratio >= 0.98`；`max_grip_slip < 1e-4`；`E8 <= 2` | 1 | 70 | 20 / 25 / 25 |
| **A03** | `polymer_elongation_ductile` | 哑铃/圆绳/宽带，大伸长（15%–55%），断后弹性回缩衰减；曲线非线性爬升骤降 | `pre_strain >= 0.15`；`local_neck_ratio >= 0.96`（均匀无颈缩，`t_necking_start=None`）；全程无出画；双轨模式导出遵守 §6.1 | 0* | 90 | 15 / 25 / 50 |
| **A04** | `polymer_brittle_strip` | 窄平条/厚条，小变形无颈缩快断；曲线线性陡升归零 | `pre_strain < 0.04`；`neck_amplitude == 0`；`local_neck_ratio >= 0.98` | 0* | 60 | 20 / 20 / 20 |
| **A05** | `polymer_film_grip_root` | 金属窄带（同材料三位置配对）+ 薄膜齐根（单源覆盖），断口严格落齐根/偏端/标距内 | 整个裂区坐标严守 `E3` 边界；上下夹唇全程可见 | 4 | 90 | 25 / 25 / 40 |
| **A06** | `composite_brittle_snap` | 碳纤/玻纤无分层层合板横贯快断；曲线线性陡升垂直归零 | `free_shard_count == 0`；`debond_opening == 0`；`has_delamination == False` | 2 | 70 | 20 / 20 / 30 |
| **A07** | `composite_interface_delam` | 4–8 层显式独立厚度子网格，界面张开+外层微屈曲+主断裂；曲线在 `delamination_start_sec` 阶梯小跌落 | 实测相邻层净距 `> 0`；零穿模；层间投影开口 `>= 3 px`；`delamination_start_sec <= t_frac_post` | 2 | 90 | 20 / 25 / 45 |
| **A08** | `ceramic_brittle_snap` | 氧化铝/氮化硅/微晶玻璃，极小变形（`< 1.5%`）脆断；曲线刚性急升垂直跌零 | `pre_strain < 0.015`；断面清晰可见正间隙 | 2 | 60 | 25 / 20 / 15 |
| **A09** | `partial_crack_connected` | 陶瓷扁条/缺口金属板，3D 裂口+中央桥（反例：表面划痕开口 `=0`）；正例曲线在 `crack_start_sec` 斜率折减留残余载荷，反例平滑上升 | **按变体分支**：`pos` 全程单连通 + 投影裂口宽 `>= 3 px` + 桥宽比 `[0.18, 0.40]` + 12+4 采样命中裂口；`neg`(划痕) 全程单连通 + 裂口开口 `== 0` + 桥宽比 `== 1.0` + 划痕清晰可辨（**不适用动态裂口命中门禁，保留并标无开裂**） | 4 | 90 | 20 / 25 / 45 |
| **A10** | `explosive_fragmentation` | CFRP 扁条 / 陶瓷玻璃圆棒，**正例（Train 65 源）采用 3D Voronoi 15–35 凸多面体 + Bullet RB 落台，同族难负例（Train 35 源）为 2 截快断 / 局部毛束**；正例高储能单帧陡降振铃 | **按变体分支**：`pos`(爆炸，Train 65 源) `free_shard_count ∈ [15, 35]`、体积误差 `< 1%`、事件后 `[+2,+15]` 帧视野内运动碎片体积 `>= 60%`、末态悬浮 `== 0`；`neg`(2 截快断/局部毛束难负例，Train 35 源) `free_shard_count == 0` 且通过对应断口/毛束检查 | 4 | 100 *(65 正 + 35 负)* | 30 / 35 / 35 |
| **A11** | `unclamped_slip_pullout` | 高分子带/金属板带夹口参考刻度，上夹具解耦滑移脱出（反例：有效夹持伸长）；正例曲线位移增但载荷平台粘滑/提前掉载 | **按变体分支**：`pos`(未夹紧) 终态相对滑移 `>= 0.35 * embed`、标距应变 `< 0.02`、单连通；`neg`(有效夹持伸长反例) `max_grip_slip < 1e-4`、`pre_strain >= 0.12`、`local_neck_ratio >= 0.96`、单连通 | 4 | 90 | 20 / 25 / 45 |
| **A12** | `post_fracture_degrip` | 高分子带/金属板，断前 100% 锁定夹持受载，断裂后 2–8 帧残段滑脱；曲线断前正常上升、断裂归零后脱夹 | 断前 `max_grip_slip < 1e-4` 且 `pre_strain >= 0.05`；断后残段位移脱离夹唇 | 2 | 60 | 15 / 20 / 25 |
| **A13** | `intact_load_hold` | 金属颈缩停载 / 高分子伸长停载，全程未断裂；曲线到达平台保持非零 | 全程单连通分量 `== 1`；无裂口、无滑移；高分子停载额外校验 `local_neck_ratio >= 0.96` | 0* | 50 | 10 / 14 / 26 |
| **A14** | `video_anomaly_control` | 关键区 3D 遮挡 / 5.x Compositor 重度失焦 / 关键区出画（正例）vs 干净 / 同面积非关键遮挡 / 相机轻偏但关键区完整可见（反例） | **按变体与异常子型分支**：`pos`(关键异常，以下三者满足其一即可)：① 关键遮挡（目标区遮挡 `>= 65%`）；② 重度失焦（`defocus_radius >= 12 px`）；③ 关键区出画（按逐帧关键断口/夹口 2D 投影包围盒与画框交集判定 `key_roi_in_frame_ratio <= 0.35`，即出画 `>= 65%`，允许无遮挡且 `defocus_radius == 0`），三者均按逐帧实测起止时刻写入精确 `video_anomaly_spans`；`neg`(干净 / 非关键遮挡 / 相机轻偏关键区完整可见) 目标区遮挡 `== 0%`、`defocus_radius == 0`、`key_roi_in_frame_ratio == 1.0`、`video_anomaly_spans == []` | 4 | 50 | 10 / 10 / 30 |
| **合计** | — | — | — | **30** *(+6 ROI = 36)* | **1,080** *(100% `BLENDER_WORKBENCH`)* | **270 (25.0%) / 324 (30.0%) / 486 (45.0%)** |

> *说明：① 逐行验算：`Eval 主源 = 1+1+0+0+4+2+2+2+4+4+4+2+0+4 = 30`，`Train 总计 = 1,080`（短片 `5–20 s` = 270、中片 `20–60 s` = 324、长慢加载片 `60–220 s` = 486，全部由 `BLENDER_WORKBENCH` + Bullet 刚体统一生成）；② `A09`/`A10`/`A11`/`A14` 门禁均按 `variant ∈ {"pos", "neg"}` 严格条件分支；③ `A03`/`A13` 在 Eval 中由 A11 `neg` 间接覆盖，写入 `secondary_coverage_archetypes: ["A03", "A13"]`。*

### 3.2 `eval-virtual-v1` 36 条源片精确反事实配对清册（严守同材料同外形配对）

Eval 36 条源片覆盖短/中/长三档时长（常规/高动态配对锁定 `12–30 s`，长慢加载代表配对如延性颈缩、未夹紧慢滑移锁定 `60–120 s`，完全断裂源的断裂事件位于 `[0.45*G1, 0.85*G1]` 且距结尾 `>= 3.2 s`）。**硬红线：每一组反事实配对的 `positive` 与 `negative` 必须锁定完全相同的共同实验条件（材料、外形、夹具、机位、灯光、总时长 `G1`、起载时刻 `G2` 与观测截点 $t_{\text{end}}$），严禁跨材料组对**；其中断裂事件字段（`G3`/`G4`/`E8`）仅在配对双方均存在且需要对齐的断裂事件时同组锁定，跨结局配对（如 M2 中未断裂滑移 A11 与完全断裂后脱夹 A12）不跨源锁定 `G3`/`G4`/`E8`，各源分别校验；跨材料补充样明确记为单源覆盖（`single_source_coverage`）：

| 模块 | 目标诊断维度 | 正例源 ID | 负例源 ID（严守同材料同外观） | 源数 | 配对与覆盖说明 |
|---|---|---|---|---:|---|
| **M1 爆炸性断裂（三联 × 2 材料）** | 待激活槽位 `爆炸性断裂` + `脆性断裂` | `veval_v1_exp_cfrp_pos`<br>`veval_v1_exp_cfrp_pos`<br>`veval_v1_exp_cer_pos`<br>`veval_v1_exp_cer_pos` | `veval_v1_cfrp_snap_base`（同 CFRP 2 截脆断）<br>`veval_v1_exp_cfrp_broom`（同 CFRP 局部毛束）<br>`veval_v1_cer_snap_base`（同陶瓷 2 截脆断）<br>`veval_v1_exp_cer_single`（同陶瓷单裂脆断） | 6 *(A10=4, A06=1, A08=1)* | 4 组同材料反事实配对；同时贡献 2 源脆断 |
| **M2 未夹紧 vs 断后脱夹（三联 × 2 材料）** | 待激活槽位 `未夹紧`（含曲线打滑对照 + 断后脱夹难负例解耦） | `veval_v1_slip_poly_pos`（`未夹紧=1`）<br>`veval_v1_slip_poly_pos`（`未夹紧=1`）<br>`veval_v1_slip_metal_pos`（`未夹紧=1`）<br>`veval_v1_slip_metal_pos`（`未夹紧=1`） | `veval_v1_slip_poly_neg`（同高分子有效伸长，`未夹紧=0`）<br>`veval_v1_degrip_poly_pos`（同高分子断后脱夹难负例，`未夹紧=0`）<br>`veval_v1_slip_metal_neg`（同金属有效伸长，`未夹紧=0`）<br>`veval_v1_degrip_metal_pos`（同金属断后脱夹难负例，`未夹紧=0`） | 6 *(A11=4, A12=2)* | 4 组同材料 `未夹紧` 正/负配对（专门验证不把断后脱夹误判为未夹紧）；2 条 `*_neg` 兼覆盖 A03/A13 |
| **M3 开裂压力测试与界面分离** | Head 1 `断裂状态`防误报压力测试（A09）+ Head 4 `界面分离`（A07） | `veval_v1_delam_cfrp_pos`（`界面分离=1`）<br>`veval_v1_delam_gfrp_pos`（`界面分离=1`）<br>**A09 状态压力集**：`veval_v1_crack_cer_pos`, `veval_v1_crack_metal_pos` | `veval_v1_cfrp_snap_base`（**与 M1 锁同三联外观**，`界面分离=0`）<br>`veval_v1_gfrp_snap_neg`（同玻纤无分层，`界面分离=0`）<br>**A09 外观基线**：`veval_v1_crack_cer_neg`, `veval_v1_crack_metal_neg`（划痕） | 8 *(A09=4, A07=2, A06=1, A08第2源 `veval_v1_cer_snap_rod`=1)* | 界面分离 2 对入 `eval_pairs.json`；**A09 在当前无 `开裂` 头的 `DEC-009` 契约下不进相反真值配对分母，单列为 `crack_not_yet_fractured_stress`（验证明显裂口仍判 `未断裂`）；仅若后续 `DEC-010` 额外激活可选 `开裂` 头时才作为 `开裂` 正负配对评分** |
| **M4 同材料三位置 + 金属脆/韧 + 视频异常** | Head 3 `断裂位置` / Head 2 `断裂模式` / Head 4 `视频异常` | **同材料金属位置**：`veval_v1_site_metal_root`, `veval_v1_site_metal_outside`<br>**同材料金属脆/韧**：`veval_v1_metal_brittle_pos`<br>**视频异常**：`veval_v1_anom_occl_key`, `veval_v1_anom_defocus_key` | **同材料金属位置对照**：`veval_v1_site_metal_gauge`（均同金属窄带同场景）<br>**同材料韧断对照**：`veval_v1_metal_ductile_neg`（同金属圆棒）<br>**异常对照**：`veval_v1_anom_clean`, `veval_v1_anom_occl_nonkey` | 10 *(A05=4, A01=1, A02=1, A14=4)* | **位置配对严格同金属窄带**（2 对：`root vs gauge`、`outside vs gauge`）；第 4 条 A05 `veval_v1_site_film_root`（高分子薄膜齐根）显式记为**单源覆盖（不与金属配对）** |
| **ROI 退化对照（`w_200_400`）** | 中低画幅分辨率/延迟退化诊断（爆炸/未夹紧配对 + 开裂状态压力） | `veval_v1_lowres_exp_pos`<br>`veval_v1_lowres_slip_pos`<br>`veval_v1_lowres_crack_pos` *(状态压力)* | `veval_v1_lowres_exp_neg`<br>`veval_v1_lowres_slip_neg`<br>`veval_v1_lowres_crack_neg` *(划痕基线)* | **+6** *(爆炸/未夹紧 2 对入 `eval_pairs.json` + 开裂 2 源入低画幅压力单列)* | 独立源 ID `veval_v1_lowres_*`，物理 ROI 紧裁宽 `280–360 px`；低画幅开裂与 M3 同口径，不在无 `开裂` 头时混入正负相反配对分母 |

---

## §4 6 轴防泄漏硬隔离规格（含实测色板指纹与 AST 门禁）

为防止 `Qwen3-VL-8B` 视觉编码器靠渲染风、色板或夹具记忆在 `eval-virtual-v1` 上虚高，`pipeline/gates/anti_leakage.py` 在渲染前与打包前双端强校验以下 **6 轴硬隔离**：

1. **命名空间与种子空间隔离**：Train 仅限 `vtrain_v1_*`（`seed ∈ [100_000_000, 499_999_999]`），Eval 仅限 `veval_v1_*`（`seed ∈ [900_000_000, 999_999_999]`），交集为 `∅`。
2. **渲染引擎硬隔离（全 Blender 生态下守住既有设计失效条件 #3）**：`train-aug-v1` 100% 强制 `render_engine == "BLENDER_WORKBENCH"`（**严禁 `BLENDER_EEVEE` 或 `CYCLES` 及任何 PBR 着色器节点**）；`eval-virtual-v1` 100% 独占 `render_engine == "BLENDER_EEVEE"` + PBR 材质 + `camera_type == "PERSP"`（60–75 mm）。
3. **资产物理分仓 + AST 静态零导入单测**：`pipeline/assets/eval_assets/` 与 `pipeline/engines/blender_eval/` 解析全部 Python AST，断言零 `import` `train_assets`、`blender_train`、`generator` 或 `review`。
4. **全矩阵色板 CIELAB `ΔE >= 15.0` 排除球（覆盖试样、背景、夹具三类颜色）**：
   - **既有训练池实测已占用 34 色**（来自 `review/visual-space-20261121/scene-index.csv`）：
     `#429D96`, `#49AFD7`, `#595D65`, `#5B6370`, `#5D6772`, `#5F9FAA`, `#637583`, `#93816C`, `#956589`, `#986C9D`, `#9BAD71`, `#9BB5AE`, `#9D5239`, `#AB7695`, `#ABAC70`, `#B5BAB9`, `#B7B9C4`, `#BD925E`, `#BDD2DB`, `#BE905B`, `#C37A49`, `#C47F59`, `#C8CED0`, `#CB9677`, `#CC7751`, `#CCA77C`, `#D8AB48`, `#D9A757`, `#DBC071`, `#E2D8CA`, `#E5D8BD`, `#E9E5DF`, `#EC795F`, `#F2E5D3`。
   - **双池锁定离散色表**：Phase 1 预先锁定 Eval 独占离散 PBR 色表（含 Phase 0 已验证的 `#1B2028`、`#B92942`、`#E09EB5` 及扩展色，覆盖试样/夹具/背景），并锁定 Train 扩展离散白名单处于全部 Eval 色值 `CIELAB ΔE >= 15.0` 排除球之外；CI 直接校验全矩阵 `min_delta_e >= 15.0`。
5. **反事实双门禁（防捷径 + 防微弱机制假通过）**：
   - 同组 `pair_id` 的 `pos`/`neg` 必须满足：材料/外形/夹具/场景配置 100% 相同、**首帧 `SSIM >= 0.99`**；
   - 事件发生后峰值 ROI 差异满足 **`roi_peak_ssim <= 0.985` 且 `changed_pixels_ge40 >= 800`**（继承 Phase 0 `audit_report.json` 实测门禁）。
6. **零真实源引用隔离**：两批全部源片强制 `reference_source_id: null`、`real_source_ids: []`。

---

## §5 双轨渲染引擎与 Blender 5.2.1 工程实现指南

### 5.1 `pipeline/engines/blender_eval/`（Eval 独占 `BLENDER_EEVEE` PBR）

规避本机 Blender 5.2.1 LTS 实测验证的 **3 个运行时陷阱**：
1. **纯 Python/NumPy 3D Voronoi 切割（禁 `cell_fracture`）**：本机无 `object_fracture_cell` 插件；用 `bmesh.ops.bisect_plane(..., clear_outer=True, use_snap_center=False)` + `bmesh.ops.contextual_create` 封口切割 15–35 个凸多面体（含 1–2 个合并大残段），切割前后体积误差 `< 1%`。
2. **无头 Bullet Rigid Body 逐帧步进/烘焙**：`--background` 下直接跳帧不会推进物理；必须逐帧 `for f in range(1, total_frames + 1): scene.frame_set(f)` 或 `bpy.ops.ptcache.bake_all(bake=True)`。夹持端残段保持 `kinematic=True`，标距碎片在断裂帧切 `kinematic=False` 并施加弹性释能初速度脉冲，落于 `PASSIVE` 带唇边接料托盘（零悬浮）。
3. **Blender 5.2 合成器 API（`NodeGroupOutput`）**：`scene.node_tree` 已废弃，且按本机 Blender 5.2 内置脚本（`scripts/startup/bl_operators/clip.py:718-725`）规范创建合成节点组：
   ```python
   ng = bpy.data.node_groups.new("EvalAnomalyComp", "CompositorNodeTree")
   scene.compositing_node_group = ng
   ng.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
   rl = ng.nodes.new("CompositorNodeRLayers")
   blur = ng.nodes.new("CompositorNodeBlur")  # 或 CompositorNodeDefocus
   out = ng.nodes.new("NodeGroupOutput")
   ng.links.new(rl.outputs["Image"], blur.inputs["Image"])
   ng.links.new(blur.outputs["Image"], out.inputs["Image"])
   ```
   并在 Phase 2 用 A14 单帧失焦渲染完成实机验收。

### 5.2 `pipeline/engines/blender_train/`（Train 100% `BLENDER_WORKBENCH` + Bullet 刚体）

- 全部 1,080 条训练增广源片统一在 Blender 5.2.1 中生成，强制 `scene.render.engine = 'BLENDER_WORKBENCH'`（零 EEVEE/PBR 节点），使用 `pipeline/assets/train_assets/` 的独立机架、夹具、离散白名单色表与 35–45 mm / 100 mm / 正交镜头；
- 全部 14 个模板族均享受原生 3D 网格、真实立体遮挡、5.x 合成器失焦（A14）与真实 Bullet Rigid Body 刚体物理（A10 的 **65 条爆炸正例**全部使用真实 3D Voronoi + Bullet 刚体落台，采用与 Eval 差异化的碎片数与分布参数；同族 **35 条难负例**为 2 截快断/局部毛束，`free_shard_count == 0`，单测按 `variant` 核对两类均有成员且总数等于 100）；
- 支持 `--workers` 多进程并发（按本机 M4 24 GB 内存限制同时跑 2–4 个 `--background` Blender 实例）、`--resume` 断点续跑、精确记录每条真实 `render_seconds`，单条过门禁编码后立即清理临时 PNG 帧目录。

### 5.3 长视频（`60–220 s`）三段自适应渲染与流式编码机制

针对 60–220 秒的慢加载长片（如 180 秒 × 30 fps = 5,400 帧），为避免纯逐帧渲染导致单条耗时过长，引入**三段自适应渲染策略**（全部配置与实际渲染帧索引写入 `metadata/<id>.json` 保持 100% 可追溯）：

1. **高动态事件区（100% 逐帧全额渲染）**：覆盖关键形变/事件前 3 秒（含局部颈缩加速期、起裂/分层/滑移/爆炸/脱夹）至断后运动衰减停止（通常 6–15 秒），每一帧均由 Blender 独立真实渲染（刚体先逐帧烘焙）；
2. **漫长均匀慢加载区（自适应关键帧步长渲染）**：在试样缓慢匀速加载、每秒位移仅数像素的前段，按像素位移阈值每 `stride ∈ [4, 10]` 帧由 Blender 真实渲染 1 个关键帧，中间帧在 Python 编码管线中用轻量线性帧混合或同帧保持补齐为严格恒定 25/30 fps，**同时 `curves/<id>.csv` 仍保持 100% 逐帧精确物理求值**；
3. **断后完全静止区（零额外渲染复用）**：运动完全停止后直接复用末帧像素流式喂给 `ffmpeg` 编码。由此一条 3 分钟长片实际 Blender 仅需渲染约 **350–650 帧**，兼顾真实长跨度 M-RoPE 时间戳与本机可落地吞吐量。

### 5.4 `pipeline/engines/postprocess/imaging.py`（L3 物理 ROI 紧裁与成像退化）

读取逐帧试样+双夹口 2D 投影包围盒并集 `(x_min, y_min, x_max, y_max)`，严禁全景整图缩扁，按目标画幅档构造偶数宽高且 `W × H <= 865,000 px` 的物理 ROI：
- `w_gt_400`：完整机架或宽视场（如 `960×720`、`900×900`、`720×960`）；
- `w_200_400`：包围盒外扩 `15%–25%` 紧裁（如 `300×640`、`320×576`）；
- `w_le_200`（Train 20% 比例）：包围盒外扩 `8%–15%` 紧裁（如 `180×540`），若细裂纹投影 `< 1.5 px` 则在时间轴中标记该尺度下不可辨，防止向训练灌入不可见伪正例。

---

## §6 对齐 `DEC-009` 的源级时间轴与四头真值派生规格

本方案彻底对齐下游 `TensileAgent-Finetune/script/streaming_data/timeline.py`（`SourceTimeline`）与 `derive_labels.py`（`derive_streaming_target()`），**不再使用旧离线 11 字段平铺键，也不再把纯断后 `已断裂` 作为 Head 1 目标**：

### 6.1 源级时间轴与因果 12+4 截点派生规则

1. **核心四头真值（100% 复用 `derive_streaming_target(entry, t_end, frame_timestamps)`）**：
   - **`head_state`** ∈ `("未断裂", "发生断裂", "无法判断")`：
     - `t_end <= t_frac_pre`（或无断裂源 `source_state == "未断裂"`）→ `"未断裂"`；
     - `t_end >= t_frac_post`（且非关键异常遮挡）→ `"发生断裂"`；
     - 断裂窗被 `video_anomaly_spans` 遮挡且 `fracture_window_unjudgeable == True` → `"无法判断"`。
   - **`head_mode`** ∈ `("韧性断裂", "半脆半韧断裂", "脆性断裂", "无法判断")` & **`head_site`** ∈ `("标距内", "标距外非根部", "夹持根部", "无法判断")`：
     - **权威词表映射（防位置真值静默丢失）**：上游 `metadata/<id>.json` 保留 `DESIGN.md` 6 组原词（如 `夹口根部`、`陶瓷`），但导出 `streaming_timelines.jsonl`（与 28 列 `labels.csv`）时，**强制复用 `generator/export_video_labels.py:251-259` 的映射表将 `夹口根部 → 夹持根部`、`陶瓷 → 其他(无机非)`**，确保 `authoritative_site` 严格落在下游 `SITE_LABELS` 内；
     - **半脆半韧双轨落盘规则（消除 `DESIGN.md:77` 与 `label.md:42` 冲突）**：对「均匀伸长 + 无明显局部颈缩（`local_neck_ratio >= 0.96`）+ 快速断裂」的完整样本，上游逐源 `metadata/<id>.json` 按 `docs/DESIGN.md:77` 保留项目整片视觉判据（`单一主要破坏类别 = 半脆半韧断裂` 或按模板原设定记录）；导出下游 `streaming_timelines.jsonl` 时，严格按 `TensileAgent-Finetune/docs/label.md:42` 判定——**仅当样本显式构造了可分指的脆性与韧性双区域/双阶段证据时 `authoritative_mode` 才填 `"半脆半韧断裂"`，若仅为均匀伸长无颈缩快断则填 `"无法判断"`，且 `t_necking_start = None`（`is_pre_fracture_warning == False`）**；
     - 早期无局部颈缩（`state == "未断裂"` 且 `t_end < t_necking_start` 或 `t_necking_start is None`）→ 均为 `"无法判断"`；
     - 进入局部颈缩前兆期（`state == "未断裂"` 且 `t_necking_start is not None` 且 `t_end >= t_necking_start`，严格按 `local_neck_ratio <= 0.85` 触发，**均匀大伸长高分子 `t_necking_start = None` 绝不误触发**）→ `is_pre_fracture_warning = True`、`head_mode = "韧性断裂"`、`head_site = authoritative_site`；
     - 发生断裂（`state == "发生断裂"`）→ 映射后的 `authoritative_mode` 与 `authoritative_site`。
   - **解码时间表单一权威源（杜绝 25/30/24 fps 双向舍入错位）**：下游 `init_timeline.py:71` 直接以 FFprobe 解码的 `best_effort_timestamp_time` 十进制文本数组 `media["timestamps"]` 作为帧时刻。因此打包导出 `streaming_timelines.jsonl`、`curves/<id>.csv` 与 `eval_pairs.json` 时，**所有事件锚点时刻（`t_frac_pre`/`t_frac_post`/`t_necking_start`/`delamination_start_sec`/`unclamped_start_sec`/`explosive_start_sec`）、曲线 `time_sec`、采样时刻及评测截点 `eval_t_end_sec`，一律按整数帧索引查同一份实际编码后 FFprobe `best_effort_timestamp_time` 解码时间表**（离线纯 Schema 单测无视频时按同一份模拟解码时间表查表），严禁上游用 `frame_idx / fps` 而下游用 FFprobe 文本导致向上/向下舍入方向（如 24 fps 索引 145 向上舍入 `6.041667` 触发前缀校验异常、或索引 146 向下舍入 `6.083333` 导致事件首帧判为 `"无法判断"`）出现错位。
   - **`head_aux` / `aux_mask`**（`["视频异常", "界面分离"]`）：
     - `视频异常`：在 12+4 采样帧中满足「最后 4 帧任一命中 `video_anomaly_spans` 或 16 帧总命中 `>= 50%`」→ `1`，否则 `0`；
     - `界面分离`：非复材 `aux_mask[1] = 0`（推理门控输出 `不适用`）；复材有 `delamination_start_sec` 时按 `int(t_end >= delamination_start_sec)` 且 `aux_mask[1] = 1`；无分层复材 `delam_label=0, delam_mask=1`。
2. **待激活槽位真值扩展与 A09 可评分边界（供 `DEC-010` 激活）**：
   - 在 `streaming_timelines.jsonl` 中同步输出精确起止时刻（全双精度 / 编码 PTS）：`has_unclamped` / `unclamped_start_sec`、`has_explosive_fracture` / `explosive_start_sec`、`has_partial_crack` / `crack_start_sec`；
   - 当 `t_end >= unclamped_start_sec`（A11 `pos` 且 12+4 最近 4 帧命中滑移位移或同步曲线打滑平台）→ `unclamped_label = 1, unclamped_mask = 1`；A11 `neg` / 正常夹持（含 A12 断后脱夹）→ `unclamped_label = 0, unclamped_mask = 1`；
   - 当 `t_end >= explosive_start_sec`（A10 `pos` 且 12+4 采样帧命中空中飞散碎片或台面残骸）→ `explosive_label = 1, explosive_mask = 1`；普通 2 截脆断/毛束反例/非爆炸源 → `explosive_label = 0, explosive_mask = 1`；
   - **A09 开裂样本的可评分口径**：在仅激活 `未夹紧`/`爆炸性断裂`（无 `开裂` 分类头）的契约下，A09 `pos`（3D 裂口未贯通）单列为 **`crack_not_yet_fractured_stress` 状态诊断分母**（验证 `head_state == "未断裂"` 防误报断裂），**不计入要求正负预测相反的 `eval_pairs.json`**；仅当 `DEC-010` 明确增设可评分 `开裂` 输出位时，才启用 A09 `pos` vs `neg`（表面划痕）的开裂正负配对评分。
3. **12+4 因果采样覆盖门禁（按变体精确区分，修补划痕负例误杀）**：
   - 对每一条源片，使用下游 `sample_streaming_frame_indices(end_frame, fps, total_k=16, recent_k=4, recent_window_sec=2.0)` 预演其标准训练/测评截点集合；
   - **正例（A10 `pos` / A11 `pos` / A09 `pos` / A07）**：目标事件截点 $t_{\text{end}}$ 的 16 帧中必须至少命中 `>= 1` 帧关键动态/残骸视觉证据（如爆炸飞散或台面残骸、可见滑移、投影 `>= 3 px` 裂口/层间开口），漏帧则调整事件时刻重采或丢弃；
   - **负例（A09 `neg` 表面划痕 / A10 `neg` 2截或毛束 / A11 `neg` 有效伸长 / A14 `neg` 干净或非关键遮挡）**：使用负例专属视觉门禁（确保零裂口/零碎片/零滑移/零关键遮挡且外观清晰可辨），**绝不套用正例动态事件命中门禁**。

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
│   │   ├── archetypes.py            # A01-A14 模板族注册表 + 同步曲线模型 + 源级时间轴导出
│   │   └── samplers.py              # build_eval_plan() + build_train_plan() (约束 Sobol)
│   ├── assets/
│   │   ├── eval_assets/             # Eval 独占: rig.py, materials.py, lighting.py (零跨池 import)
│   │   └── train_assets/            # Train 专用: palette.py, meshes.py, workbench_rig.py
│   ├── engines/
│   │   ├── blender_eval/            # EEVEE PBR: voronoi_explosive.py, mechanics_scenes.py, compositor_anomaly.py
│   │   ├── blender_train/           # 100% BLENDER_WORKBENCH + Bullet RB + 三段自适应渲染
│   │   └── postprocess/
│   │       └── imaging.py           # 2D 投影包围盒物理 ROI 紧裁 + L3 成像退化 + 4×4 接触表
│   ├── gates/
│   │   ├── anti_leakage.py          # 6 轴防泄漏全检 (CIELAB ΔE>=15, AST, 种子/引擎互斥)
│   │   └── telemetry_audit.py       # 几何/体积/曲线同步/解码/12+4 落地/首帧 SSIM/峰值 ROI 差异
│   └── export/
│       └── packager.py              # 上游源清单 manifest.json + 逐源 metadata/ + curves/ + streaming_timelines.jsonl + 28 列 labels.csv
└── tests/
    └── test_pipeline_schema_and_isolation.py  # 零 MP4/bpy 离线单测
```

### 7.2 关键数据契约 Schema 示例

1. **`datasets/<version>/streaming_timelines.jsonl`（每条源片 1 行，100% 兼容下游 `SourceTimeline` 与 `derive_streaming_target()`）**：
```json
{
  "source_id": "vtrain_v1_A10_0042",
  "archetype": "A10",
  "variant": "pos",
  "fold_assignment": {"fold_0": "virtual_train", "fold_1": "virtual_train", "fold_2": "virtual_train"},
  "material_type": "复材",
  "fps": 30.0,
  "total_frames": 2400,
  "duration_sec": 80.0,
  "source_state": "发生断裂",
  "fracture_frame_pre": 1800,
  "fracture_frame_post": 1801,
  "t_frac_pre": 60.0,
  "t_frac_post": 60.033333,
  "authoritative_mode": "脆性断裂",
  "authoritative_site": "标距内",
  "is_composite": true,
  "has_delamination": false,
  "t_necking_start": null,
  "delamination_start_sec": null,
  "fracture_window_unjudgeable": false,
  "video_anomaly_spans": [],
  "video_anomaly_unknown_spans": [],
  "source_video_anomaly_unknown": false,
  "source_video_anomaly_unlocalized": false,
  "has_unclamped": false,
  "unclamped_start_sec": null,
  "has_explosive_fracture": true,
  "explosive_start_sec": 60.033333,
  "has_partial_crack": false,
  "crack_start_sec": null,
  "curve_path": "curves/vtrain_v1_A10_0042.csv",
  "timestamp_source": "ffprobe_best_effort_timestamp_time",
  "eval_sample_t_ends": [40.0, 60.0, 60.033333, 65.0]
}
```
> **CI 机械校验**：离线单测须直接将上述示例及关键模板族样例送入与下游 `derive_streaming_target()` 同口径的校验函数，精确断言：
> 1. **解码时间表首帧精度（覆盖双向舍入）**：所有时间点均按整数帧索引查同一份 FFprobe `best_effort_timestamp_time` 解码时间表（Phase 2 用真实编码视频同时覆盖向上舍入与向下舍入的帧索引，如 24 fps 索引 145/146 及 30 fps 索引 1801/1802），断言事件前一帧严格返回 `head_state == "未断裂"`、事件首帧严格返回 `head_state == "发生断裂"` 且 `t_end >= explosive_start_sec`（`explosive_label == 1`），无前缀校验异常；
> 2. **位置映射精确值**：对 M4 的 `root`（上游 `夹口根部`→映射 `夹持根部`）、`outside`（`标距外非根部`）、`gauge`（`标距内`）三个源分别断言精确 `head_site` 值，杜绝静默退化为 `"无法判断"`；
> 3. **双轨模式与预警解耦**：用一个「均匀伸长无颈缩快断」实例同时断言上游 `metadata` 整片判据、下游 `authoritative_mode == "无法判断"` 与 `is_pre_fracture_warning == False`，另用 A01 局部颈缩期断言 `is_pre_fracture_warning == True`；
> 4. **配对分阶段可评分守卫**：**Phase 1/2** 校验 `eval_pairs.json` 每条配对的 `target_head` 属于当前已激活头或已登记待激活槽位（`slot_status ∈ {"active", "pending_activation"}`）、同材料同外形配置一致且预留真值正负严格不等，同时在 `tensile-jev-4head/1` 下将 `pending_activation` 配对排除出当前评分分母；**Phase 5** 加载 `DEC-010` 激活契约后再断言对应模型输出头存在并正式纳入评分分母（并用同一对样本分别验证激活前后两种行为）。

2. **`datasets/<version>/curves/<id>.csv`（同步归一化载荷-位移曲线，与视频帧 1:1 对齐，时间列查同一份 FFprobe 解码时间表）**：
```csv
frame_idx,time_sec,jaw_displacement,gauge_strain,nominal_load_norm,curve_regime
0,0.000000,0.000000,0.000000,0.000000,idle
1800,60.000000,0.042100,0.011000,0.998500,peak_elastic
1801,60.033333,0.042392,0.000000,0.000000,explosive_drop
```
> **防曲线标签泄漏红线**：下游模型曲线融合层**仅允许读取纯数值观测列 `[time_sec, jaw_displacement, gauge_strain, nominal_load_norm]` 且严格截断至 `time_sec <= t_end`**（因果零未来曲线泄漏）；`curve_regime` 仅用于上游物理审计与调试，**严禁输入模型**（CI 单测篡改 `curve_regime` 或 `time_sec > t_end` 行必须产生完全一致的模型输入张量）。

3. **`datasets/eval-virtual-v1/eval_pairs.json`（同材料同外形反事实配对表，绑定共同观测截点 `eval_t_end_frame` / `eval_t_end_sec` 与槽位状态 `slot_status`）**：
```json
[
  {
    "pair_id": "eval_v1_site_metal_root_vs_gauge",
    "target_head": "site",
    "target_label": "夹持根部",
    "slot_status": "active",
    "positive_source_id": "veval_v1_site_metal_root",
    "negative_source_id": "veval_v1_site_metal_gauge",
    "eval_t_end_frame": 480,
    "eval_t_end_sec": 16.0,
    "shared_material_and_profile": "metal_narrow_strip"
  },
  {
    "pair_id": "eval_v1_slip_poly_vs_clamped",
    "target_head": "未夹紧",
    "target_label": "是",
    "slot_status": "pending_activation",
    "positive_source_id": "veval_v1_slip_poly_pos",
    "negative_source_id": "veval_v1_slip_poly_neg",
    "eval_t_end_frame": 2160,
    "eval_t_end_sec": 72.0,
    "shared_material_and_profile": "polymer_strip_long_slow"
  }
]
```

4. **CI 与既有脚本适配（Phase 1 必改）**：
   - `pytest.ini`：`pythonpath = . generator`（确保本机与 CI 可直接导入 `pipeline` 与 `generator`）；
   - `.github/workflows/pr-checks.yml`：`syntax-and-json-check` 同时编译 `generator/**/*.py` 与 `pipeline/**/*.py`（Job 名不变，无缝受 `protect-main` 保护）；
   - `review/<批名>/.review-queue-ignore`：`pipeline/run_batch.py pilot` 输出首例接触表进 `review/` 时自动写 `.review-queue-ignore`，不破坏 `python3 generator/export_video_labels.py --summary`；
   - `.gitignore`（Phase 1 必补）：新增 `datasets/*/curves/*.csv` 忽略规则，并在 Phase 1 及首次打包验收时执行 `git check-ignore -v --no-index datasets/train-aug-v1/curves/probe.csv`（退出码须为 `0`），确保未压缩大体积曲线 CSV 永不意外污染 Git 工作树。

---

## §8 分阶段 PR 实施路线图、单源验通门禁与并发保护

每阶段严格按本仓 `AGENTS.md` 执行（独立 worktree + `work/*` 分支 + PR 门禁）。**共享资源防并发占坑时机（严格遵循 `AGENTS.md` §一.4）**：本仓受保护共享资源包含 `_work/`、`datasets/*/manifest.json` 与 `datasets/*/labels.*`；因此 **Phase 1 纯代码与静态单测可照常先行，而 Phase 2、Phase 3、Phase 4 凡准备首次向 `_work/` 写入任何渲染产物之前，必须先跑 `gh pr list --state open` 探针确认空闲，并先提交变更单 `docs/changes/` 开 Draft PR 占坑，再启动首次渲染与后续打包**。**前置顺序闸门（对齐下游 `DEC-009` 第 38 行）**：在 **Phase 2 启动首次实际产片渲染前，还须先核对下游 `TensileAgent-Finetune` 已归档的「纯真实 Fold 0 流式基线跑通记录」**（已有记录可直接引用放行；若尚未跑通而确需提前产片，须先经用户批准修订下游 `DEC-009` 先后顺序再启动渲染）：

| 阶段 | 建议分支 / PR | 核心交付物 | 实测闸门与通过标准 |
|---|---|---|---|
| **Phase 1：底座、CI 与防泄漏框架** | `work/pipeline-foundation` | `pytest.ini`、`.gitignore`（补 `datasets/*/curves/*.csv`）、`.github/workflows/pr-checks.yml`、`pipeline/{schema,gates,export}/`、`pipeline/assets/` 离散色板表 + `tests/test_pipeline_schema_and_isolation.py`（不写入 `_work/` 或 `datasets/`） | 离线 `pytest` 全绿（6 轴防泄漏、AST 零跨池 import、CIELAB 全矩阵 `ΔE >= 15.0`、含 **E8** 与 G2–G5 的完整参数校验覆盖 `G1=5.0/7.9/8.0/60.0 s` 恒非空边界与 A09/A11 未断裂正例与全断三例且**用 M2 实际源 ID `veval_v1_slip_poly_pos`（A11：`G4=None, E8=None`）与 `veval_v1_degrip_poly_pos`（A12：`G3/G4/E8` 齐全）及金属组同配对断言跨结局整对放行，同时保留 A12 缺 `G3` 必拒收反例**、含 **E5** 的完整参数校验接受 `veval_v1_exp_cer_single` 单裂负例与 A10 `65 正 + 35 负` 配额、A14 门禁配对验证“纯相机偏移关键区出画正例”与“偏移但关键区完整可见负例”、位置映射与解码时间表首帧边界、同材料配对及 `pending_activation` 分阶段门禁）+ `git check-ignore -v --no-index datasets/train-aug-v1/curves/probe.csv` 退出码 `0` |
| **Phase 2：前置核验 + 占坑 + 单源跑通 + 测评批 `eval-virtual-v1`** | `work/eval-virtual-v1` | `pipeline/{assets/eval_assets,engines/blender_eval}/` → **① 下游基线核验 + 共享资源占坑**：先核对下游纯真实 Fold 0 跑通记录，再按 `AGENTS.md` §一.4 检查在途 PR 并提交变更单开 Draft PR 锁定 `_work/` 与 `datasets/`；**② 单源全链探针**：先用 1 条源片跑通 MP4 + 逐源 `metadata/<id>.json` + `curves/<id>.csv` + `streaming_timelines.jsonl`（FFprobe 解码时间表覆盖向上/向下舍入帧索引）并在下游 `derive_labels.py`/`sampler.py` 验通；③ 出 6 条（3 对，含 1 对长慢加载片）先导片采集真实 `render_seconds` 并核验 Blender 5.2 `NodeGroupOutput` 失焦；④ 通过后出齐 36 源打包 `datasets/eval-virtual-v1/` 并转正 PR | 首帧 `SSIM >= 0.99`、断后峰值 ROI 差异过线、全部物理/解码/曲线同步/12+4 落地门禁通过、**用户逐源验收 36 源与 4×4 拼图** |
| **Phase 3：占坑 + 千条训练批 14 族首例放行** | `work/train-aug-pilots` | `pipeline/{assets/train_assets,engines/{blender_train,postprocess}}/` → **① 首次写 `_work/` 前按 `AGENTS.md` §一.4 开 Draft PR 占坑**；② 渲染 14 个模板族首例（14 源，覆盖短/中/长慢加载档与三段自适应渲染，实测 `BLENDER_WORKBENCH` `render_seconds`）输出至 `review/train-aug-v1-pilot/`（自动写 `.review-queue-ignore`）并转正 PR | 实测 `BLENDER_WORKBENCH` 三档时长单条耗时校准 Phase 4 排期；**用户逐族放行 14 个首例的画面、同步曲线、物理 ROI 裁幅与时间轴真值** |
| **Phase 4：占坑 + 千条训练批满编生产与盲抽** | `work/train-aug-v1` | **① 首次写 `_work/` 与 `datasets/` 前按 `AGENTS.md` §一.4 开 Draft PR 占坑**；② 按 `train_plan.json` 批量产出 1,080 长源（100% `BLENDER_WORKBENCH` + Bullet RB + 三段自适应渲染，270 短 / 324 中 / 486 长慢加载，分批 `--resume` 执行）+ 逐源 `metadata/` + 同步 `curves/` + `streaming_timelines.jsonl` + 60–100 源分层盲抽 → 打包 `datasets/train-aug-v1/` 并转正 PR | 自动门禁全绿（按变体分支不误杀负例，不达标者重采补齐）；**5%–10% 分层盲抽任一族错误率 `<= 2%`**；支持从交付包直接复核任意单条配置与标签依据 |
| **Phase 5：下游 `DEC-010` 接入与流式消融** | 下游仓分仓 PR | 在 `TensileAgent-Finetune` 落盘 `DEC-010` + 完成 §9 的 4 项增量 PR → 正式激活 `pending_activation` 槽位配对、接入 `eval-virtual-v1` 并行诊断与 `train-aug-v1` 流式四头混合训练消融 | 真实 Fold 0 流式验证集指标 + `eval-virtual-v1` 同截点反事实配对一致率（含激活后的 `未夹紧`/`爆炸性断裂` 槽位）并列汇报 |

---

## §9 下游 `TensileAgent-Finetune` 精确增量接口清单（对齐 `DEC-009`，分仓独立 PR）

基于下游 `main @ 6fcb1b2` 实测源码（`script/streaming_data/` + `script/jev_cls/` 已落地），下游仓仅需以下 **4 项增量改动**即可消费本方案产出的两批虚拟数据集（不在本仓实施，按分仓 PR 推进）：

1. **治理决策 `docs/decisions/0010-virtual-streaming-eval-and-aug.md`（`DEC-010`，避开已占用的 `DEC-009`）**：
   - 正式确立 `eval-virtual-v1`（独立并行流式诊断轨，永久禁训）与 `train-aug-v1`（可控比例流式训练增广轨）的双轨使用边界；
   - 定义从 `tensile-jev-4head/1` 升级激活 `DISABLED_SLOTS`（`未夹紧` / `爆炸性断裂`；若需把 A09 纳入正负开裂评分则一并声明可选 `开裂` 辅助位，否则 A09 仅作 Head 1 `crack_not_yet_fractured_stress` 单列诊断）与同步曲线融合头的版本化契约（如 `tensile-jev-4head/2`）。
2. **两阶段导入封签脚本（含逐源 `metadata/` 实体移交与缺件拒收）**：上游 `BlenderTensileVideo` 干净提交后，实体 `rsync` 复制 `videos/`、`metadata/`、`labels.csv`、`streaming_timelines.jsonl`、`curves/` 及 `eval_pairs.json`（Eval 批）至 `data/virtual/<version>/`，在目标目录按上游源清单逐成员核对视频摘要（读取上游成员字段 `sha256`，与 `generator/export_video_labels.py:412` 一致；注：`video_sha256` 仅为导出器检查报告输出字段，勿将其当源清单键名）、`metadata_sha256`（缺失任一 `metadata/<id>.json` 或哈希不符立即拒绝封签）、`curve_sha256` 与 `streaming_timelines.jsonl` 哈希，再读取上游 `git_head`、`working_tree_dirty == false` 与上游 `manifest_sha256` 合并封签 `data/virtual/<version>/manifest.json`（不改历史 V1 包边界）。
3. **扩展 `script/streaming_data/` 支持虚拟源时间轴与因果曲线加载**：
   - 新增虚拟源加载入口，读取 `data/virtual/{eval-virtual-v1,train-aug-v1}/streaming_timelines.jsonl`，按每个成员显式声明的 `curve_path` 读取对应的 `curves/<id>.csv` 并校验行数 `== total_frames`；模型曲线输入**仅取纯数值观测列 `[time_sec, jaw_displacement, gauge_strain, nominal_load_norm]` 且截断至 `time_sec <= t_end`（严禁读取 `curve_regime`）**，复用 `sample_streaming_frame_indices()`（12+4 因果采样）与 `derive_streaming_target()`；
   - 强制隔离守卫：训练加载器遇到 `veval_*` 直接 `fail_closed` 报错拒收，且绝不触碰真实 `fold_k_val` / `eval-test-v1` / `DEC-007` 排除源。
4. **扩展 `script/jev_cls/` 支持反事实同截点评测与可控比例混训**：
   - 评测入口支持按 `eval_pairs.json` 在锁定观测截点 `eval_t_end_sec` 分别输出 `groups.real` 与 `groups.virtual`（含同材料反事实配对全对率），绝不跨真实/虚拟合成总分；
   - 训练入口支持 `--virtual-train-dir data/virtual/train-aug-v1 --virtual-ratio <r>`，在 `cub20`（A40 46 GB `bf16` LoRA）上开展纯真实 vs 混合增广消融对照。

> **关于已封存的旧离线五类评测工具**：若将来确需把 `eval-virtual-v1` 额外接入旧 `script/five_label_eval/` 做历史对照实验，须单开授权并明确仅限旧 8f 通道（或同步把 `freeze_virtual_subset.py`、输入身份校验与 `score.py` 通道校验一并按帧数绑定后再扩展 16f），不与本方案 `DEC-009` 流式主线混为一谈。

---

## §10 给实施 Agent（ChatGPT / Codex）的执行红线与验收命令

### 10.1 8 条不可违背的实施红线
1. **绝不修改既有只读资产**：`generator/`、`datasets/video-V1/`、`review/visual-space-20261121/`、`review/phase0-eval-comparison-20261126/` 保持逐字节不动。
2. **绝不打破 6 轴防泄漏隔离**：`train_assets` / `blender_train` 禁止使用 `BLENDER_EEVEE` 或任何 PBR 节点；`eval_assets` / `blender_eval` 禁止 import 训练或历史代码；双池色板（试样/背景/夹具）必须保持 `CIELAB ΔE >= 15.0`。
3. **绝不跨材料组反事实配对，绝不误杀负例**：每个 `eval_pairs.json` 配对必须同材料/同外形/同场景配置；A09/A10/A11/A14 门禁必须按 `variant (pos/neg)` 分支执行；均匀大伸长高分子必须通过 `local_neck_ratio` 解耦，绝不误触发 `t_necking_start` 或颈缩标签。
4. **绝不生成 `W × H > 865,000 px` 或整图缩扁的低画幅视频**：`w_200_400` / `w_le_200` 必须经 2D 试样投影包围盒物理 ROI 紧裁。
5. **绝不调用 `bpy.ops.object.cell_fracture` 或 `scene.node_tree`**：无头 Bullet Rigid Body 必须逐帧步进或 `ptcache.bake_all`；Blender 5.2 合成器须使用 `CompositorNodeTree` + `NodeGroupOutput` 显式 Image 输出插槽。
6. **必须保留逐源 `metadata/<id>.json` 与同步 `curves/<id>.csv`，绝不把临时 PNG 或逐帧顶点日志塞进 Git**：遵循 `docs/DESIGN.md:83-84` 逐源绑定 `metadata_path`/`metadata_sha256` 并在下游实体移交时逐条复验哈希；模型曲线融合仅读数值观测列且严禁喂入 `curve_regime`；绝不在上游伪造含自身 `git_head` 的下游自指清单。
7. **绝不跳过前置基线核验、单源验通、首例人审或盲抽门禁**：Phase 2 产片前必先核对下游纯真实 Fold 0 跑通记录（或获批修订 `DEC-009` 顺序），再单源跑通下游 `derive_labels.py`/`sampler.py` 并实测 `render_seconds`；Phase 3 必先让用户放行 14 个模板族首例；Phase 4 盲抽任一族错误率 `> 2%` 必须返工。
8. **严格遵守 `AGENTS.md` Git 协作规程**：独立 worktree + `work/*` 分支 + 提交说明含“以上commit由ai生成。” + 首次向 `_work/` 写渲染产物或修改 `datasets/` 前先开 Draft PR 占坑 + 绝不 push 或本地合并 `main`。

### 10.2 每个 Phase 必跑验收命令

```bash
# 1. 离线单元测试与静态契约（零 MP4 / 零 bpy 依赖）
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

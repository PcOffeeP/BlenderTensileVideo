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

### 试样回缩动作预览

用上一节相同的三条命令，单独设置 `id=t1b_a11_recoil`。这个预览专门演示下端留在夹口内、上端在松夹后自己退出来的情形。原有两条钢板可以复现作对照。新版选用 110 × 12.5 × 4 mm 的蓝绿色高分子带，夹入 8 mm。原片的白线跟随标距两端的材料点。固定镜头下，两条白线随试样下移并相互靠近。

- `specimen_recoil` 仅用于 `recoil_preview`，采用验证场景，时间轴另存 `preview_timelines/`，不分配下游折次。原 A11 未夹紧样本标距应变上限仍为 2%。预览的有限元标距应变峰值约 9.63%，不参加 A11 批量准入或模型评测。
- 将高分子带按等效线弹性材料处理。上夹具先拉伸至 13.75 mm，再于 0.5 ms 内撤去夹紧位移，轴向续行 0.2 mm。参数是作者设定。压紧时允许摩擦滑动。两侧各 45 个表面节点分别与夹爪平面比较，核对法向间距超过接触搜索距离。切向力由接触冲量求导。运动以夹紧结束时为零点，自由段按 25 个轴向位置插值，嵌入段按夹唇处材料点和顶端的位移插值，横向按泊松比近似。显示的夹爪保留绘制间隙，无法从画面还原夹紧压力。
- F51 达到持续相对滑移阈值。全片三分之二处 F240 开始松夹。F241 牵引归零，F242 首次看到端部完全退出，F243 上夹具停住，F244 出现小幅过冲，F246 起静止。标距变化与载荷分别采样。即便把上夹口固定在 F240 的位置，顶端仍会越过它。所有帧号从 0 开始，展示节奏经过重排。
- 5% 动能与内能比上限检查到松夹开始（含该步），随后单独记录回缩期峰值动能。质量缩放、阻尼、线弹性近似和时间重排限制了定量解释。这里只模拟轴向回缩，未还原参考片中的回弯，也未标定材料牌号、失压条件或实际速度。

### 金属整板下滑预览

这条独立预览演示钢板两端先后失去轴向约束。上夹口先失去牵引，下夹具随后松开，留下深槽导向和槽底限位。若下端始终牢固夹紧，这种整体下落就不成立。

先按本节开头的方法生成 `t1b_a11_sudden` 的轨迹包，再在仓库根目录运行以下命令。用新目录保存本次预览。

```bash
src=_work/a11-reproduction
out=_work/a11-reproduction/metal-drop
/Applications/Blender.app/Contents/MacOS/Blender --background --factory-startup --python-exit-code 1 \
    --python scripts/steel_drop_preview.py -- --source "$src" --out-dir "$out"
python3 scripts/steel_drop_preview.py --source "$src" --out-dir "$out" --sync
```

- 加载和卸载复用 OpenCourant 钢板轨迹。从零计帧，F105 上夹牵引归零，F106 固定上夹具，F109 下夹失去轴向约束。卸载后采用原轨迹很短的一段端部恢复，夹具不再长行程上移。上端恢复约 0.24 mm。
- 后段将整块试样作为沿导向槽运动的刚体。Blender Bullet 从静止开始计算重力下落与限位碰撞，在每秒 100 个采样点上取样，按 30 fps 展示。下移 21.5 mm 来自刚体运动。标线和夹痕带随整板一起移动。F115 上端首次完全退出，F116 已出现触底后的回跳。槽底的接触力不计入上夹牵引曲线。
- 失压顺序、槽深和接触恢复系数是演示设定。两阶段顺序拼接，忽略导向摩擦，未标定真实失压时刻或回弹量。脚本仅生成本地预览与测量记录，不导出评测时间轴或分配训练折。输出目录内 `motion.npz` 保存原轨迹帧、刚体时间、位置和求值几何，`render.json` 绑定来源和成片，同名 JSON 记录预期标签和时间点。

### 金属单端滑移的三条动作预览

用户否决了上一条双端失压的动作。这里固定下端，三条各自重新求解。上夹口黑线和双标距线都画在试样表面，随材料点移动。主片显示两个夹口，另有上夹口定焦近景与同步曲线。仅作视觉试制，不分配训练折或导出评测时间轴。

| 试算 | 上端边界条件 | 需要检查的现象 |
|---|---|---|
| A · az | 钢板夹入 16 mm，设定短时失压再压紧 | 牵引下降后恢复，试样始终留在夹口。片尾仍在拉伸，恢复牵引时允许继续滑移 |
| B · bp | 钢板只夹入 2 mm，夹爪法向闭合量不变 | 由接触求解确定滑出时刻。整个端面越过夹口，固定在上一帧的夹口位置作几何对照也能越过。另查牵引持续归零 |
| C · cs | 5 × 1.6 mm 窄钢带，夹入 3 mm。装夹前将顶端横向偏置 1.65 mm，松夹时解除横向定位 | 观察薄带材料点回弹、下端固定和上端完全脱出。偏置和释放是边界假设 |

在安装了锁定镜像、Blender、FFmpeg 和同步曲线依赖的环境中运行。每次用新的独立输出目录，脚本保留原始算例。画面配置只用于搭建摄影棚，上端实际夹入深度、夹紧量与求解网格以各自的 case.json、输入卡和成片同名 JSON 为准。

```bash
out=_work/a11-reproduction/steel-abc
python3 scripts/steel_single_end.py "$out" az bp cs
for case_id in az bp cs; do
    for view in '' '--macro'; do
        /Applications/Blender.app/Contents/MacOS/Blender --background --factory-startup --python-exit-code 1 \
            --python scripts/steel_single_end_render.py -- "$out/$case_id" $view
    done
done
python3 scripts/steel_single_end.py "$out" az bp cs --sync
```

- OpenCourant 采用线弹性钢和 TYPE7 接触。下端截面的所有节点固定，上端实际插入深度与夹爪长度分开。材料运动使用两条纵边的 X、Z 位移和整个端面的 15 个节点。截面内部插值，厚度沿用名义值。夹具沿拉伸方向使用求解位移，法向保留固定绘制间隙。咬痕是外观参照。
- 以端面最高点计算剩余夹入量。几何退出与牵引消失可能相隔数帧，端面越界后接触搜索范围内仍可能有力。牵引取接触冲量导数的非负分量，持续卸载按绝对值小于 0.001 kN 判定。标距变化取两条标线相对首帧的间距差。横向偏置属于外加定位条件，曲线不计侧向反力。
- 加载段从拉伸开始检查到预设松夹前，B 检查到横梁行程接近夹入深度，另按原滑移门槛检查至最后带载步。回弹与滑出属于瞬态过程。质量缩放、阻尼、接触罚参数、线弹性和演示时间重排限制定量解释，不能据此估计真实夹持极限、局部屈服或实际脱夹速度。

### A、B 返工 · 用初弯薄钢带观察突然失压

上一版直钢板 A 的再受力和 B 的瞬脱在全景里都不明显。保留 C，另做两条独立预览。两条都用固定斜机位拍到上下夹口。第 2 秒看试样中段回弯，再看上缘黑线和夹口之间的相对运动。A 被重新拉直一部分，B 退出后保留弯曲。曲线只作核对。

沿用上节环境，在空目录内复现。目录末级名称选择工况。每条输出主片、同步曲线、成片同名 JSON 和中间记录。

```bash
out=_work/a11-reproduction/steel-bow
for name in a3 b3; do
    python3 scripts/steel_bow.py "$out/$name" solve
    python3 scripts/steel_bow.py "$out/$name" prepare
    /Applications/Blender.app/Contents/MacOS/Blender --background --factory-startup --python-exit-code 1 \
        --python scripts/steel_bow_render.py -- "$out/$name"
    python3 scripts/steel_bow.py "$out/$name" sync
done
```

- **工况假设**　跨距 110 mm，截面 12.5 × 0.7 mm，沿厚度方向有无应力初弯。A 初弯 6.8 mm、夹入 6 mm，短暂失压再夹紧。B 初弯 7.6 mm、夹入 0.96 mm，松开后不再夹紧。两例下端截面全固定。上夹法向行程和失压时刻由作者设定，滑移、回弯和端面退出由求解取得。未模拟自发失压。
- **求解和画面**　OpenCourant 线弹性体，弹性模量 206 GPa，假设弹性限 1200 MPa 只用于变形筛查。TYPE7 接触参数未标定。截面网格 4 × 2，自由段 24 层。夹入段 A 分为 6 层，每层 1 mm。B 分为 3 层，每层 0.32 mm。用宽度中心沿厚度的三排节点重建截面，保持名义宽度，顶端采用全部 15 个求解节点。夹口法向绘制间隙包含 0.22 mm 偏置。标距取轴向投影，包含弯曲对投影的影响，不能当作材料应变。
- **核对方法**　帧从零计，F60 为松夹前最后一个画面。A 检查卸载、端面始终留在夹口内、恢复牵引和中段重新收直。B 在 F61 检查端面最高点，此后逐求解步按 F60 的夹口位置复核间隙和牵引。上夹轴向载荷取法向及切向冲量 Z 分量之和的负时间导数，曲线只显示非负部分。通道定义参见 [Altair 接触输出说明](https://2021.help.altair.com/2021/hwsolvers/rad/topics/solvers/rad/th_inter_starter_r.htm)。
- **使用范围**　加载至失压前按内能不低于 0.05 J 检查动能比。三排纵向单元边长变化不能代替完整应力场。质量缩放、阻尼、线弹性和演示时间重排限制了定量解释，不能外推到平直的 4 mm Q235B 钢板。以输入卡、settings.json 和同名 JSON 为准。studio.json 沿用摄影棚模板，其中 16 mm 用于绘制夹具和下端，实际的上端夹入深度见同名 JSON 的 insertion_mm。VAL 只表示摄影棚来源。两片仅供动作判断，未收录。

### 平直 Q235B 的夹持系统柔度试制

初弯薄带不能代表常规平直试样。新 A、B 使用同一块型的平直钢板，自由段 110 mm，截面 12.5 × 4 mm。下端锁紧，全程不断裂。这是两条独立预览，曲线只供核对，未分配折或评测标签。

使用 CalculiX 2.23、Blender、FFmpeg、NumPy、Pillow 和 OpenCV。在新的独立输出目录运行。脚本优先找 PATH 上的 ccx，另支持本机 calculix 环境。合成时可用 --font 指定中文字体。

```bash
out=_work/a11-reproduction/steel-flat
python3 scripts/steel_flat.py "$out" prepare
for name in a b; do
    for view in '' '--macro' '--locked'; do
        /Applications/Blender.app/Contents/MacOS/Blender --background --factory-startup --python-exit-code 1 \
            --python scripts/steel_single_end_render.py -- "$out/$name" $view
    done
done
python3 scripts/steel_flat.py "$out" finish
```

- **弹性部分**　CalculiX 以 1 kN 单位载荷求解 4 × 2 × 24 个 C3D8I 单元及两个串联 SPRINGA 弹簧。底面固定，顶面只耦合轴向位移。机架取通用夹持预设的 120 kN/mm。上夹具、连接和就位变形合并为等效弹簧，试算 24 和 96 kN/mm。两者都没有实机标定。对照算例使用同一界面参数，A 在各自突滑点后加载相同的力增量，B 在各自末齿临界点后走相同行程。
- **滑移部分**　按横梁行程 D = 相对位移 s + 总柔度 C × 牵引 F 求各段平衡。A 夹入 16 mm，设定达到 10.5 kN 后在 0.06 mm 内减弱至 2.8 kN，滑移停止后恢复静摩擦上限。B 夹入 2 mm，滑动阻力取 5 kN，最后 0.24 mm 假设承载力线性减至零。若弱化段的 D 随 s 下降，位移控制下跨过该段，取几乎相同 D 处的下一平衡态。B 的判据为 C × 5 kN 大于 0.24 mm。否则沿稳定分支逐渐退出。脱出后 s 还包括空行程。
- **科学边界**　有限元给出弹性柔度和节点场。滑移采用等效界面定律，未求解真实齿面接触。尤其 B 最后咬合长度很短，局部压溃、切削或提前滑脱可能改变结果。钢板仅作小变形线弹性估计。按同一横梁位置检查释放的弹性能能否覆盖滑动功，多余能量视为耗散。忽略惯性和振动，不能推出真实脱夹时长、局部应力和极限载荷。
- **画面和对照**　从零计帧，F60 和 F61 展示失稳前后两个平衡态。用自由段两边和顶面节点驱动钢板，夹内延伸段随端面平移，固定名义厚度。摄影棚的 16 mm 用于夹具外观和下端，浅夹长度见成片同名 JSON。咬痕、标线和微距灯光用于识别相对移动。两机位核对求值几何、夹口和壳体净空。locked_check 保留同几何无滑移关键帧，驱动封顶于 10.5 kN 对应行程以避免拉过弹性范围。此对照只检验单纯伸长导致的标线相对移动。
- **查看**　AB.mp4 依次展示 A、B。每个子目录的 flat_*.mp4 为无标注全景，_detail 为固定微距，_sync 为带曲线的对照。motion.npz 保存演示状态，stiff.npz 保存较硬夹具的对照，pixels.csv 来自编码后的微距画面。先看上夹口黑线和夹边是否错位，再看重新跟随或持续脱离。

### 三条完整金属单端失夹预览

每条 12 秒、30 fps。A 和 B 用平直 Q235B 钢板，分别表现突滑后重新咬合、浅夹后完全脱出。C 沿用偏心薄钢带的求解结果，撤去上端侧向约束后发生回弹。三条下端固定、试样连续。属于独立动作预览，用户对画面和标签的确认分开记录。摄影棚预设中的 val 不分配评测用途。

复现需要此前两次试制的本机归档。将 `data` 指向含有 `steel-flat/final/{a,b}` 和 `steel-abc/cs` 的目录。保留各自的同名 JSON 和所列全部文件。若从上面两节重新生成，按这些相对路径放置。使用 CalculiX 2.23、Blender 5.2.1、FFmpeg、ffprobe 和安装了 NumPy、Pillow、OpenCV 的 Python。对照片排版使用 macOS 的 Hiragino Sans GB、Helvetica Neue、Menlo。复现目录与源片目录分开。

```bash
data=_work/a11-slip
out=_work/a11-reproduction/steel-complete
blender=/Applications/Blender.app/Contents/MacOS/Blender
python3 scripts/steel_complete.py "$data" "$out/jobs"
"$blender" --background --factory-startup --python-exit-code 1 \
    --python scripts/steel_complete_render.py -- "$out/jobs" ABC --geometry
"$blender" --background --factory-startup --python-exit-code 1 \
    --python scripts/steel_complete_render.py -- "$out/jobs" ABC --locked
"$blender" --background --factory-startup --python-exit-code 1 \
    --python scripts/steel_complete_render.py -- "$out/jobs" ABC
python3 scripts/steel_complete_review.py "$out"
```

- **如何看**　`release/clean/` 为完整全景，`detail/` 为固定上夹口机位，均为 1440 × 1080。无标注的 `paired/` 将两机位同帧裁切并排。根目录的 A、B、C 为 1920 × 1080 同步对照片，曲线只供复核。根目录和 `paired/` 各有一条 ABC 连播。另有 `compare.mp4` 同步三条微距。C 的截面、镜头和力的定义与 A、B 不同。
- **时间**　从零计帧。F24 开始加载，F239 到 F240 展示主要变化，F333 后保持末态。B 和 C 的相对滑移早于 8 秒。首个相对轴向位移超过 0.02 mm 的帧仅用于记录，不能当作实验起滑标准。A 的突滑提示保留 12 帧以便读字，平衡态切换在相邻两帧内完成。全程无断裂帧。
- **运动来源**　A、B 校验旧归档并重新求 1 kN 单位解，按新行程逐帧解上节的等效界面定律，保持刚度和突滑前后的平衡态。B 的相对位移包含脱出后空行程。C 重读原始 OpenCourant 历史，保留原 F73 至 F88 的求解步和节点场作为本片 F236 至 F251，前后调整采样间隔。C 的力取上夹接触切向冲量 Z 分量的负时间导数，取非负部分，画面显示 N。它不含法向项，不能当作整机载荷。通道顺序参见 [Altair 接触输出说明](https://2021.help.altair.com/2021/hwsolvers/rad/topics/solvers/rad/th_inter_starter_r.htm)。CSV 的力列统一为 kN。
- **求值检查**　`geometry.json` 记录试样表面连接、下端重叠、夹爪法向绘制间隙和壳体净距。固定拓扑检查面邻接，逐帧用变形环顺序排查折叠，用两次渲染和独立求值记录比对标距、端面、上下夹口。检查对正安装件在轴向的接合和横向包围盒重合，范围包括夹爪与壳体、传力杆与横梁、下支座与底板。未做全机连续碰撞分析。各片同名 JSON 的 `embed_mm` 记录上端名义夹入深度。`curve.csv` 的 `signed_gap_mm` 按端面最高点逐帧计算，负值表示仍有夹入量，正值表示已分开。C 名义夹入 3 mm，偏心定位后首帧夹入量约 3.042 mm。摄影棚的 16 mm 用于下端及夹具外形，运动由 `motion.npz` 提供。
- **视觉对照**　`tracking.csv` 来自最终编码的两机位。全景跟踪上下夹具的局部纹理，微距跟踪夹口和试样表面黑线。`--locked` 只生成无相对滑移的光学参照帧。A、B 保留相同的钢板变形，让上夹具跟随端面。C 保持初始偏心形状与截面倾角，只沿轴向跟随截面中心运动。这组参照只检查单纯伸缩和投影带来的偏差，未重算另一套夹持动力学。
- **定量边界**　A、B 忽略惯性和局部压溃，机架和夹具刚度未经标定。C 存在质量缩放、阻尼和作者设定的偏置释放，原算例末段 DM/M 约 0.429、ERR 约 −99.9%。重排时间与重新采样可能改变画面曲线的采样峰值。三条均不能外推真实脱夹时长、极限载荷或实机误差。

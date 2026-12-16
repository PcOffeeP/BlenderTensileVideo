# 四层解耦虚拟拉伸管线底座与方案 B 双真物理求解器（CalculiX + OpenCourant）收口（Milestone 1）

## 一句话总结

在 `work/modular-pipeline`（PR #9）中彻底清除早期遗留的旧 `pipeline/` 6 个子目录及 3 个老单测，将 `pipeline/` 重整为严格单向依赖的四层解耦架构（`spec → solvers → timeline + post_fracture → studio + render + verify`），并按**方案 B（CalculiX 2.23 + OpenCourant ARM64 容器黄金搭档）**彻底淘汰所有手写近似物理求解器：连续体金属颈缩保留本机 CalculiX 2.23 `C3D8I`，未夹紧库仑粘滑拉脱与 4 层碳纤内聚力分层崩断全部切换为 OrbStack 原生 `linux/arm64` OpenCourant 显式有限元容器实算，并在 `_work/modular-pipeline/` 完成 3 条 600 帧成片、1600×720 动态红点同步核验片与视觉目视质检。

## 提交步骤清单

- [x] Step 1 (`d5bceae`): 登记 `_work/modular-pipeline/` 渲染试制目录占用声明并开启 Draft PR #9 占坑（不触碰 `datasets/*`、`review/*` 及在途 PR #8 的 `_work/eval36/`）。
- [x] Step 2–7 (`854b2bf`..`b95e4d4`): 首版 64 项参数可组合管线及 3 轮审查边界加固。
- [x] Step 8 (`1bb852a`): 彻底删除 `main` 遗留的旧 `pipeline/` 6 个目录（`assets/ engines/ export/ gates/ schema/ run_batch.py`）与 3 个老单测；重构为四层严格单向解耦架构（`ExperimentSpec` 物理因 vs `ProductionSpec` 导演拍摄工具解耦、AST 单测守卫 `render/post_fracture/studio` 零反向导入 `solvers`、新增 `validate_batch_diversity` 机械禁止“物理不变只换背景”重复扩批、保留全部场景资产并支持 `randomize_studio_for_sample` 同步随机化）。
- [x] Step 9: 按方案 B 完成 `pipeline/solvers/opencourant.py` 真实容器闭环（锁定 `docker.io/opencourant/opencourant:latest` ARM64 镜像 digest `sha256:b3f042fe55bd856476bd1acc8ba9c55faa3f964e9d53b53eba3b3c7de5e4e874`，自动兜底 OrbStack Docker 路径，严格遵守 `/INTER/TYPE7` 禁混 `/DT/AMS`、`mpi_ranks <= 8`、断前 `KE/IE <= 5%` 能量门禁与原生 `/PROP/CONNECT` + `/MAT/LAW59` + `/FAIL/CONNECT` 卡片）；彻底删除手写模型 `slip_contact.py`、`laminate_tows.py` 及其 legacy 预设（`SOLVER_REGISTRY` 仅留 `calculix` 与 `opencourant`）；同步更新离线单测、架构文档与 README，并在 `_work/modular-pipeline/` 端到端重跑 3 条标杆成片与同步对比片。

## 准入检查实测结果

- **Python 生成器与管线语法校验（`py_compile`）**：`generator/` 与 `pipeline/` 共 **44 个** `.py` 文件全部编译通过（0 错误）。
- **元数据、清单与预设包 JSON 合法性校验（`datasets/`、`review/`、`generator/`、`pipeline/`）**：共 **147 个** `.json` 文件全部 `json.load` 解析通过。
- **静态架构审计（`python3 -m pipeline audit`）**：`ok = true`，64 项参数（`A1–J8`）1 对 1 全部可解析，Train/Val 四类资产池严格互斥，4 份预置组合配方通过校验且训练池物理指纹唯一（防换皮）。
- **离线自动化单测（零在线 Docker / Blender / CalculiX 依赖）**：`pytest -q tests/test_composable_pipeline.py tests/test_encoders_unit.py tests/test_export_labels_unit.py` **58 passed**（含旧模块退休断言、AST 单向依赖守卫、OpenCourant 原生卡片校验、悬空 docker 软链兜底、TH CSV/VTK 删单元离线解析、`KE/IE <= 5%` 准静态能量门禁、位移域免重算重排时间轴与防换皮批产校验）。
- **端到端实测成片与视觉目视质检（产物位于 gitignored `_work/modular-pipeline/`，带 `trajectory_sha256` / `render_spec_sha256` / `mp4_sha256` 绑定）**：
  1. **`t1b_anom_unclamped_slip`（OpenCourant ARM64 `/INTER/TYPE7 Ifric=4`）**：容器求解 **2.80 s**，峰值载荷 **3.503 kN**，在 **`u = 16.2347 mm`（`F461`）精准脱夹归零 `0.000 kN`**，总摩擦耗散能 `57.26 J`；600 帧 MP4（`960×720`）与 `1600×720` 动态红点同步核验片全部通过 `ffprobe` 与目视核查（试样滑脱露白、最终与上夹具拉开清晰空气间隙、无穿模）。
  2. **`t1b_anom_cfrp_delam`（OpenCourant ARM64 4-Ply + `/MAT/LAW59` `/FAIL/CONNECT` + Blender Bullet）**：容器求解 **14.54 s**，峰值载荷 **28.45 kN**，断前准静态 **`max(KE/IE) = 0.00419`（`0.42% << 5%`）**，真实删除 **62 个铺层单元 + 46 个内聚力胶层单元**，崩断释能动能比 `23.8%`；Bullet 14/14 碎丝全部落定静止（末速度 `0.00000 m/s`），毛刷直线度偏差 `0.00000000 mm`、断后回摆 `0.00000000 mm`；600 帧 MP4 与同步核验片通过 `ffprobe` 与目视核查（碳纤笔直刚挺、无面条弯曲、无穿模）。
  3. **`t1a_metal_ductile_fea`（CalculiX 2.23 `C3D8I`）**：求解 **21.03 s**（70 步收敛），峰值载荷 **21.79 kN**（`UTS = 435.75 MPa`，截断真应变 `0.8000`），NECK 预警 `t_necking_start = 13.167 s`，`F434/F435` 断裂分离；600 帧 MP4 与同步核验片通过 `ffprobe` 与目视核查（局部收腰颈缩、断后干净拉开暗缝并保留永久塑性颈缩、标距线精准归属残段）。

## 重点审查与已知轻度视觉细节披露

- **涉及范围**：删除旧 `pipeline/{assets,engines,export,gates,schema,run_batch.py}` 与 3 个老单测、淘汰 `slip_contact.py`/`laminate_tows.py` 手写求解器；重构 `pipeline/{spec,solvers,timeline,post_fracture,studio,render,verify,presets,cli.py}`、更新 `.github/workflows/pr-checks.yml`、`docs/composable-virtual-video-architecture.md`、`pipeline/README.md`、`tests/test_composable_pipeline.py` 与本变更单；`generator/`、`datasets/`、`review/` 零改动。
- **已知轻度视觉打磨项（非阻塞，后续视觉调优可调参改进）**：
  - `t1b_anom_cfrp_delam` 断后 `coasting_disp_mm = 2.8 mm` 开口相对紧凑，远景视角下上下参差断茬间距较小（特写中清晰可见无穿模）；
  - `t1a_metal_ductile_fea` 颈缩区特写可见轻微网格平直分面感，后续可在 Blender 渲染层补充平滑着色（`shade_smooth`）。

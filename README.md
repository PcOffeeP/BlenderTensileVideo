# Blender 拉伸实验模拟视频

用 Blender 制作金属、高分子、复材和陶瓷试样的拉伸视频，为多模态模型提供可追溯的整片样本。每条样片记录可见行为、生成配置、来源、作者假设和标签确认范围。

## 使用正式数据

[video-V1 数据包](datasets/video-V1/) 收录用户于 2026-10-10 确认的 **65 条验证视频**。每条 20 秒、30 fps、600 帧，包含高分子 28 条、复材 18 条、金属 15 条、陶瓷 4 条。

| 要做什么 | 打开哪里 |
|---|---|
| 读取标签、按 ID 找视频 | [labels.csv](datasets/video-V1/labels.csv) 的每行对应 [videos/](datasets/video-V1/videos/) 中的 `<id>.mp4` |
| 查看某条样本的来源、参数、事件和历史判断 | [metadata/](datasets/video-V1/metadata/) 中的 `<id>.json` |
| 验证文件、查验收范围和有效标签 | [manifest.json](datasets/video-V1/manifest.json) 保存成员、相对路径、SHA-256 和标签修订依据 |

CSV 按参考表 `annotation-table-full.csv` 的 28 列导出。断裂时间点以秒计，前后帧从 0 起，对应试样在模拟中最终失去贯通连接的事件；清晰度为成片的宽×高。逐片现象的依据与未知项见[标签导出规则](generator/README.md#统一视频标注导出)。27 条有逐片接受记录，另 38 条经复核后随整批确认。金属平板及薄膜根部两条的有效断裂模式已于 2026-11-10 确认为韧性断裂。V1 的用途为整片验证，切片标签及训练发布另行判定。

V1 的[单参数设计](docs/history/video-v1/fracture-variation-stage1.md)、[组合验证设计](docs/history/video-v1/fracture-coupling-validation.md)和[首批新增计划](docs/history/video-v1/training-batch1-design.md)已归档到 `docs/history/video-v1/`。历史元数据中指向这三篇文档的旧路径，可按原文件名在归档目录查阅。

## 审核候选

打开 [review/](review/) 即可看片，标准待审批次中每条 MP4 旁的同名 JSON 记录其审核状态。当前包含 **1 个标准待审批次（58 条）** 与 **1 个 Phase 0 对比参考包**：

| 目录 | 定位与待确认事项 |
|---|---|
| [独立外观与装夹，58 条](review/visual-space-20261121/) | 虚拟训练扩充候选（初批 12 条 + 24 条材料与结局扩展 + 22 条倾角与夹具宽度扩展，见[58 条样片索引](review/visual-space-20261121/scene-index.csv)）。对照总览：[53 秒新旧对照](review/visual-space-20261121/overview/Tensile-Visual-Space.mp4)、[24 条扩展对照](review/visual-space-20261121/overview/Tensile-Expansion-24.mp4)、[22 条倾角对照](review/visual-space-20261121/overview/Tensile-Inclined-22.mp4)。技术与独立复核见 `audit/`，全部 58 条的画面与标签待用户确认。 |
| [Phase 0 虚拟测评对照与交接包](review/phase0-eval-comparison-20261126/) | 非候选对比参考包（已通过 `.review-queue-ignore` 排除出标准候选统计）。含 3 组共 6 条 Blender 5.2.1 EEVEE 正反配对试样（爆炸性断裂、未夹紧滑脱、局部开裂）、[三组总览](review/phase0-eval-comparison-20261126/phase0_3pair_overview.mp4)与自动审计报告 [audit_report.json](review/phase0-eval-comparison-20261126/audit_report.json)；完整跨仓设计见[虚拟测评方案](docs/virtual-eval-v1-design-proposal-20261126.md)。 |

## 制作与收录

1. **选样。** 按[项目设计](docs/DESIGN.md)确定用途、适用的拉伸行为及参数搭配，再从[参数与测量规范](docs/video-generation-parameters.md)选择基准、变化项、固定条件和检查方法。面向下游微调的两批虚拟视频（`eval-virtual-v1` 与千条级 `train-aug-v1`）统一参数化实施蓝图见[双批虚拟视频生成方案](docs/dual-batch-virtual-video-plan.md)。
2. **制作。** 按[生成器说明](generator/README.md)在 `_work/<任务>/` 生成、检查和返工。保留适用的几何测量、时序和最终编码证据。
3. **送审。** 将可观看的 MP4 和同名 JSON 放入 `review/<批次>/`，分别记录技术核验、画面及标签确认。
4. **收录。** 用户确认用途后，将配对文件纳入指定版本的数据集，核验校验值并重导标签。已交付 V1 的成员固定。旧批次另有 22 个拟生成配置受几何检查阻断，若重启，先处理狗骨间隙和金属韧断体积回归。

从项目根目录运行 `python3 generator/export_video_labels.py --summary` 可查询当前正式数据集与本地配对完整的标准审核队列数量（仅需 Python 标准库；在不含 `.mp4` 的纯 Git 检出目录中需本地视频就位）。独立交接时复制整个数据包即可；如需重导 CSV/XLSX，再使用[标签导出器](generator/README.md#统一视频标注导出)（需要 `openpyxl` 和 `ffprobe`）。项目协作见 [AGENTS.md](AGENTS.md)。

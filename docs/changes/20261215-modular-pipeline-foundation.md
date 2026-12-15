# 可组合虚拟拉伸管线底座与首批 3 标杆物理刚体验真（Milestone 1）

## 一句话总结

原先按示例分散编写的试制脚本无法面向 10 类 64 项参数（`A1–J8`）自由拼装，且碳纤维复材断裂存在非物理柔性扭曲摆动；本次在 `pipeline/` 下建立正交 5 积木 + 6 解耦子模块 + 双物理求解器（CalculiX 3D FEA 与接触/层合损伤）+ Blender Bullet 刚体崩断的可组合 Python 包，独立占用 `_work/modular-pipeline/` 重跑首批 3 条标杆并重渲碳纤维刚性崩坏成片。

## 提交步骤清单

- [x] Step 1: 登记 `_work/modular-pipeline/` 渲染试制目录占用声明并开启 Draft PR 占坑（不触碰 `datasets/*`、`review/*` 及在途 PR #8 的 `_work/eval36/`）。
- [ ] Step 2: 落盘 10 类 64 项正交可组合架构与物理约束设计规范（`docs/composable-virtual-video-architecture.md`）。
- [ ] Step 3: 实现 `pipeline/` 6 大可组合子模块（`blocks`、`presets`、`solvers`、`trajectories`、`fracture_rb`、`studios`、`renderer`、`verify`）及分阶段 CLI/Python API 与离线单测。
- [ ] Step 4: 基于新包在 `_work/modular-pipeline/` 完成首批 3 条标杆轨迹求解与碳纤 Bullet 刚体崩断 600 帧成片渲染核验，追加实测结果后转正 PR。

## 准入检查实测结果

- 在途 PR 资源冲突检查：`gh pr list --state open` 仅见 Draft PR #8（占用 `_work/eval36/`、`review/eval36-20261214/`、`datasets/eval-virtual-v1/`），与本分支独立目录 `_work/modular-pipeline/` 无任何交集。
- Python 生成器语法校验（`py_compile`）：基线 `67c5fb8` 已通过，后续代码提交完成后更新实测数量。
- 元数据与清单 JSON 合法性校验（`datasets/`、`review/`、`generator/`）：本分支不修改既有正式样本清单与历史审片包。
- 视频/样本目视核对（如涉及成片制作或收录）：渲染产物仅落于 `.gitignore` 忽略的 `_work/modular-pipeline/`，待成片解码抽帧目视核验后补充帧级记录。

## 重点审查与风险提示

- **涉及范围**：`docs/`、`pipeline/`、`tests/`、`.github/workflows/pr-checks.yml`；渲染临时产物与 MP4 仅写入 `_work/modular-pipeline/`（不入 Git），`generator/`、`datasets/video-V1/` 与 `review/` 保持只读零改动。
- **时间窗口与回滚方式**：自本 Draft PR 开启至合并或关闭期间占用 `_work/modular-pipeline/`；如需回滚，仅需撤回本分支提交并删除 `_work/modular-pipeline/` 独立目录，不影响主线或其他工作树。
- **已知边界 / 待后续跟进**：Milestone 1 聚焦完整 6 模块可组合底座 + 双求解器统一轨迹包 + Bullet 刚体崩断及首批 3 条标杆（金属延性颈缩 FEA、未夹紧库仑粘滑、碳纤分层刚性崩断）；其余材料/异常预设（高分子超弹性大伸长、陶瓷 3D 裂口张开、Voronoi 爆炸多面体、合成器遮挡/失焦及成批反事实配对）在首轮视频验收通过后于 Milestone 2 横向扩展。

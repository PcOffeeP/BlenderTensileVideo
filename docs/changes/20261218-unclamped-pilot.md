# 未夹紧双子模式、两项视觉打磨与首批 Pilot 试吃小包生产（`work/unclamped-pilot`）

## 变更意图与范围

1. **未夹紧两类物理子模式（按 2026-12-18 视觉验收反馈扩展）**：
   - 在 Layer 1 `ApparatusClampSpec` 新增 `slip_subtype: Literal["gradual_stick_slip", "sudden_pop_out"] = "gradual_stick_slip"`，并在 `experiment_physics_fingerprint` 中仅对 `clamp_state == "未夹紧"` 生效；
   - **`gradual_stick_slip`（渐进粘滑 + 末段残余咬合突脱）**：OpenCourant `/INTER/TYPE7` 改用有限长度夹口咬合齿区（保持粘滑中段持续残余咬合载荷，末段离开齿区时载荷干脆突卸归零），叠加脱夹后 3–5 帧受阻尼弹性微回缩（零长周期摇摆，标距线与咬痕带同步贴合）；
   - **`sudden_pop_out`（高载瞬间打滑瞬间脱离）**：前期高摩擦近零滑移正常爬升至高载，达到临界失稳后夹口瞬间失去咬合并于数帧内快速脱出、载荷垂直掉零，同样配 3–5 帧干脆微回缩；
   - 保持严格准静态能量门禁（`KE / IE <= 5%`）、全帧机架柔度守恒（`|ch - jaw - F/k_m| <= 1e-3 mm`）及 `/TH/NODE/3` 实算节点滑移口径。
2. **PR #9 遗留的两处轻度视觉打磨**：
   - 金属延性颈缩（`field_3d`）：在 Blender 渲染层对试样外侧面开启平滑着色并配 38° `EDGE_SPLIT` 修饰器（消除颈缩曲面网格平直分面感，同时保留 90° 棱边锐度与断口粗晶粒平直着色）；
   - 碳纤分层崩断（`cfrp_rigid_wedge_bullet_burst`）：将 `coasting_disp_mm` 由 `2.8 mm` 调大至 `5.5 mm`，提升中近景下上下参差断茬开口辨识度。
3. **两阶段交付节奏**：
   - **阶段 1（先过眼）**：4 条首例（未夹紧 2 子模式 + 金属平滑着色 + 碳纤开口加大）实算重渲与 1600×720 动态红点同步核验片，交用户肉眼确认；
   - **阶段 2（首例过眼后扩批）**：新增轻量批量采样与下游导出打包脚本，生成首批 30–50 条试吃小包（Pilot），供下游 Fold 0 混训验真。

## 涉及受保护共享资源与隔离窗口

- **占用渲染目录**：`_work/unclamped-pilot/`（gitignored，不触碰 `datasets/video-V1/`、`review/`、`_work/modular-pipeline/` 及其他目录）。
- **预计时间窗口**：2026-12-18 至 PR 合并/关闭。
- **备份与回滚方式**：全部代码变更位于独立分支 `work/unclamped-pilot`（基于 `main @ 939e180`），所有历史正式数据包与旧脚本零修改；若需回滚直接关闭 PR 并清理本地 worktree 与 `_work/unclamped-pilot/` 即可。

## 进行状态

- [x] 阶段 1：未夹紧 2 子模式 + 2 项视觉打磨编码、单测（78 passed）与 4 条首例成片及 1600×720 动态红点同步核验片完成，待用户肉眼过眼确认
- [ ] 阶段 2：批量采样/导出打包与首批 30–50 条 Pilot 小包生成

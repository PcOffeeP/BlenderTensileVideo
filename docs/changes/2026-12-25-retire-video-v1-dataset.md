# 变更单：退役并移除旧版 `datasets/video-V1/` 历史数据包

- **分支**：`work/retire-video-v1`
- **日期**：2026-12-25
- **意图**：按用户 2026-12-25 明确授权彻底退役并删除旧版 `datasets/video-V1/`（65 个本地 `.mp4` 视频已物理删除，本次移除剩余 67 个 Git 追踪文本元数据文件），并同步清理强依赖它的测试类、导出脚本硬编码默认路径与文档引用，消除过期口径和断链。
- **涉及文件 / 资源**：
  - `datasets/video-V1/**`（删除 `labels.csv`、`manifest.json`、`metadata/*.json` 共 67 个文件）
  - `tests/test_export_metamorphic_and_integration.py`（移除仅验证已删 V1 静态资产的 `TestCommittedVideoV1StaticContract`）
  - `generator/export_video_labels.py`（不再默认指向已删 `datasets/video-V1/manifest.json`，改为显式必填 `--manifest`）
  - `README.md`、`generator/README.md`（同步说明 V1 已退役并修正示例命令与断链）
- **时间窗口**：2026-12-25 当日收口
- **备份与回滚方式**：删除前全部 67 个文本元数据文件均完整保存在 Git 历史（`github/main @ d7904f2`）中，可随时通过 `git revert` 无损恢复；已删除的 65 个本地 `.mp4` 属用户授权清理的历史废弃媒体。

## 已完成 + 实际验证结果

- **已移除**：`datasets/video-V1/` 下全部 67 个 Git 追踪文本元数据文件（`labels.csv`、`manifest.json`、`metadata/*.json`）。
- **已同步修改**：
  - `tests/test_export_metamorphic_and_integration.py`：移除 `TestCommittedVideoV1StaticContract`（保留通用导出单测与变异测试）。
  - `generator/export_video_labels.py`：将 `--manifest` 改为显式必填，移除已失效的 `datasets/video-V1/manifest.json` 默认值及文档示例。
  - `README.md`、`generator/README.md`：标注 `datasets/video-V1/` 已退役移除，修正导出示例与断链。
- **本地验证实测**：
  - `py_compile`：`generator/` 与 `pipeline/` 共 47 个 `.py` 文件全部通过。
  - JSON 校验：`datasets/`、`review/`、`generator/`、`pipeline/` 共 81 个 `.json` 文件全部合法。
  - 离线测试：`uv run --with pytest --with openpyxl --with numpy pytest -q -m "not blender"` → `209 passed, 1 deselected in 7.99s`。
  - 架构审计：`uv run --with numpy python3 -m pipeline audit` → `"ok": true`（4 组隔离池均为 `true`）。
  - 跨仓回归核验（只读）：`TensileKnowledgeBase` 运行 `uv run --extra dev pytest -q tests/test_bootstrap_and_contracts.py tests/test_visual_ingest_and_review.py` → `29 passed`。

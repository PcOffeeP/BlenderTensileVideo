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

# 虚拟拉伸数据包 v2

唯一真理源是 [tensile_virtual_dataset_v2.json](../contracts/tensile_virtual_dataset_v2.json)。
`tensile-virtual-dataset/2` 约定视频、时间轴、配对、曲线、分区隔离和签收记录。
训练头、禁用槽位、回放采样策略由消费端管理。契约摘要按去掉 `contract_hash` 的规范 JSON 计算，
与工件文件本身的字节摘要不同。

## 迁移与检查

在仓库根目录运行，使用 Python 3.11+、Git 和 PATH 中的 ffprobe。请换成实际路径。

```bash
python3 -m pipeline.dataset.virtual_dataset migrate \
  "virtual-media/旧包" "virtual-media/新版预览" --dataset-version roi34-v2-preview --workers 4
python3 -m pipeline.dataset.virtual_dataset validate "virtual-media/新版预览"
```

旧包应包含 train、validation、test、curves 四个分区。目标目录必须尚不存在且位于源目录之外。
省略版本号时取目标目录名。导出记录当前仓库提交及工作树状态，训练集逐片探测 PTS，
其他分区使用原时间戳重算摘要。工具在临时目录完成全量校验后才将包移到目标路径。
成功时输出版本和各分区数量，失败时以非零状态退出。

媒体、曲线和辅助文件在同一文件系统上使用硬链接，跨设备时复制。
**请勿原地编辑硬链接文件**，修改内容也会影响源包。返工时写入新文件再替换。
旧的 streaming_timelines.jsonl 和 replay.jsonl 不随包迁移。以 timeline_v2.json 和原始 PTS 为准。

单独分发某个分区时保留原 dataset_manifest.json 和完整 non_train_guard。
校验器会核对本地分区的清单、摘要、时间轴和媒体，并用非训练分区的隔离清单检查交叉重叠。
缺席分区的文件内容无法在本地复验。

## 分级签收

- 迁移结果一律为 `preview`，时间轴为 `machine_ready`。结构校验通过不能代替画面、材料和标签复核。
- train 只用于训练增广，curves 只用于曲线配对。两者允许分层抽检 `sampled_accepted`，
  记录 `stratified_sampling`、正数样本量、错误数、复核时间和备注，也可逐条人工签收。
- validation 与 test 分别用于虚拟验证和留出测试，正式使用须 `human_accepted`。
  记录 `full_human_review` 和复核时间，逐条确认边界与异常，复材还须确认分层，再将时间轴置为 `reviewed`。
- 任一正式签收都要求从干净工作树导出。按真实复核结果更新分区 acceptance、files 摘要、
  顶层分区状态和 manifest_sha256，重新运行 validate。非训练分区始终禁止用于训练。

运行 `python3 -m pipeline.dataset.review "virtual-media/新版预览" --split train` 打开本机审片页。
train 默认抽 40 条，curves 抽 16 条，可用 `--sample-size 20 --seed 42` 调整或用 `--all` 全审。
validation、test 始终全审。按 A 通过、D 记问题、R 重置，方向键换片，空格控制播放。
进度存于 `_work/v2-review/<版本>/<分区>.json`，可用 `--state-file` 指定包外路径。
追加 `--show-queue` 输出队列与进度 JSON。沿用看片时的抽样参数，加 `--finalize sampled_accepted --notes "复核说明"` 可直接签收。
全员通过后可用 `--finalize human_accepted`。签收会替换包内相关 JSON 并自检，校验失败自动恢复。

## 后续接入 pipeline 的四项适配

1. 配方阶段按用途分配独立的来源 ID、机架族与物理签名，保留同分区内的对照关系。
2. 渲染阶段输出偶数边长的 3∶4 成片，按契约限制短边和总像素，并从编码视频提取逐帧 PTS。
3. 时间轴导出按 virtual 角色落盘，将事件精确对齐到 PTS，保留可复核的异常区间和审计标记。
4. 封包阶段按原始帧生成配对，记录曲线应变方法和实际求解来源，生成隔离清单并执行全包校验。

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

## 逐条审片与阶段性封包

迁移得到的源包为 `preview`，时间轴为 `machine_ready`。使用 Python 3.11+ 在仓库根目录启动本地审核页。
服务默认仅监听 `127.0.0.1`（端口 8768）。手机端或跨设备审核时可加 `--lan`（监听 `0.0.0.0`）或
`--host <局域网或 Tailscale IP>`；非回环监听会自动启用本次启动有效（重启后失效）的访问口令（`?key=...` + `HttpOnly` Cookie，电脑与手机可重复使用同一链接）并打印手机可用链接，
Mac 长时间挂后台可加 `caffeinate -i` 防休眠断联。可用 `--port` 改端口，或加 `--no-browser` 后自行打开终端中的地址。

```bash
src="virtual-media/roi34-20261221-r2-v2"
python3 -m pipeline.dataset.review "$src" --split train
# 手机端通过局域网或 Tailscale 访问（终端会输出带 ?key= 的完整链接）
caffeinate -i python3 -m pipeline.dataset.review "$src" --split train --lan --no-browser
```

按源清单顺序加载所选分区的全部视频。重启时回到首条待看视频，源条目指纹有变化时撤销对应旧决定并提示。
请逐条确认画面、材料、事件边界和异常，复材还要确认界面分离。可用左右键切换视频，空格播放或暂停。

- **A 保存并通过**。标签正确时直接按 A。保存后会自动清除源 CSV 中的机器自动备注，无改动写入「人工审查通过」，改过标签自动写入「人工审查修改：字段（旧→新）」并在末尾追加手填补充（如有）。有误时修改右侧字段，暂停并用「取当前帧」写入帧号或原始 PTS。
  范围断裂须清空两个精确帧再填上下界。改为未断裂时自动把「现象_断后脱夹」同步置为「否」。
  视频异常使用左闭右开区间，终点可取片尾；异常期间若遮挡到无法判断状态，可追加「不可判区间」（须被异常区间覆盖且不吞事件起点），留空即确认仍可判断并清除待核查标记。恢复原标签后仍须按 A 保存。
- **D 丢弃**。可选快捷原因或填写说明。只移除输出目录中的关联文件和记录，在「已丢弃」中仍可回看源片并重新通过。
  **R 重置**会将这一条退回待看。切换视频前请保存需要保留的修改。
- **封包校验**只收录当前已通过的条目，至少需要一条。可以按批次重复封包，无需先看完整个分区。
  validation 和 test 仅保留双方均通过且修改后标签仍符合原判据的完整配对，至少要有一组有效配对；因丢弃或改标签导致冲突的配对会自动移出并在弹窗列出。

源目录只读。默认输出在同级目录，名称去掉末尾的 `-v2` 再加 `-reviewed`，上例为
`virtual-media/roi34-20261221-r2-reviewed`。用 `--output-dir` 指定独立目录，两包不得相互包含。
默认台账位于仓库的 `_work/v2-review/<输出目录名>/`，可用 `--state-dir` 指到两包之外。
同一批次请固定这两个路径，使用专用空目录起步，避免多个服务同时写同一输出包。

每次决定立即更新通过样本的 28 列 `labels.csv`（UTF-8 BOM）、`timeline_v2.json` 及关联媒体。
同盘使用硬链接，跨盘复制。**不要原地编辑媒体或曲线**。台账中的 `<分区>_progress.json` 用于续审，
`<分区>_rejected.csv` 和 `<分区>_label_edits.csv` 分别记录当前丢弃原因和已通过样本相对源标签的改动。

命令行也可查看进度并封包。指定了自定义路径时，以下命令须带上相同的路径参数。

```bash
python3 -m pipeline.dataset.review "$src" --split train --show-status
python3 -m pipeline.dataset.review "$src" --split train --finalize --notes "第一批逐条核对"
python3 -m pipeline.dataset.virtual_dataset validate "virtual-media/roi34-20261221-r2-reviewed"
```

源包须由干净工作树导出。封包会重建该分区的时间戳、配对、附表、清单和摘要，保留其他已封分区和非训练隔离信息。
每条时间轴标为 `reviewed`，分区按 `full_human_review` 记为 `human_accepted`。完整检查包含视频哈希和曲线，
失败时回滚本次封包。继续修改后输出回到过渡状态，须重新封包校验成功才能交付。
校验会读取包内所有本地分区，请先封好当前分区再开始下一分区。train 仅用于增广，validation 用于虚拟验证，
test 用于留出测试，curves 用于曲线配对。任何非训练分区均禁止用于训练。程序校验不能代替人工核对。

## 后续接入 pipeline 的四项适配

1. 配方阶段按用途分配独立的来源 ID、机架族与物理签名，保留同分区内的对照关系。
2. 渲染阶段输出偶数边长的 3∶4 成片，按契约限制短边和总像素，并从编码视频提取逐帧 PTS。
3. 时间轴导出按 virtual 角色落盘，将事件精确对齐到 PTS，保留可复核的异常区间和审计标记。
4. 封包阶段按原始帧生成配对，记录曲线应变方法和实际求解来源，生成隔离清单并执行全包校验。

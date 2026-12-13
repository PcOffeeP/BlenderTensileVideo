# 双批虚拟视频管线 · Phase 2 预检与先导片

在仓库根目录执行下列只读命令。两条命令均输出 JSON 到标准输出。

```bash
python3 -m pipeline.run_batch plan --source veval_v1_site_metal_gauge
python3 -m pipeline.run_batch audit
```

`plan` 展开测评配置。两批的配额和资产隔离先统一检查。`audit` 对测评源逐帧求解夹具位移、局部颈缩、定性载荷与事件截点。这里的时钟按名义帧率模拟，不能用于数据交付。

在 Blender 5.2.1 的独立 Python 进程中检查三维场景和 Bullet 步进，可按下列方式启动。只建临时场景，不渲染或保存文件。

```bash
/Applications/Blender.app/Contents/MacOS/Blender --background --factory-startup --python-exit-code 1 \
  --python-expr 'import sys, os; sys.path.insert(0, os.getcwd()); sys.argv=["run_batch","scene-check"]; from pipeline.run_batch import main; main()'
```

- `Motion` 用初始材料坐标积分，两端夹持区域应变为零。载荷按归一化的行为曲线给定，回缩、碎片初速度与阻尼为演示设定。未夹紧完全滑出后保持试样长度，夹具继续行进，载荷归零。
- `scene-check` 检查标称投影、取景、部分关键帧网格、分层边缘和刚体运动。碎块可见比例按移动质心落入画框的体积加权，末态检查位移与接料区域。深度遮挡、完整碰撞接触与像素效果仍需产片核验。
- `export.eval_source` 提供只读媒体探测、曲线与时间轴组装，以及用下游真实采样和标签函数交叉核对的接口。单测用合成观测和模拟解码表，未形成真实样片验收依据。

## 一般产片顺序

按[实施计划 §8](../docs/dual-batch-virtual-video-plan.md)核对纯真实 Fold 0 流式基线归档并完成共享资源占用登记。当前命令行不提供产片入口。下一步先跑单源，核验真实解码时刻、逐帧几何、曲线同步、最终画面与下游接口，再推进六条先导片。正式清单、标签和用户验收仍需另行办理。

### 独立先导片

2026-12-13 用户批准本批在纯真实 Fold 0 归档前先制作测评源片，暂不接入训练或评测。占用范围见[变更单](../docs/changes/20261213-eval-a12-pilot.md)。以下为受限于本批的 Python 接口，运行前须确认共享资源仍归本任务使用。

在 Blender 5.2.1 中把仓库根加入 Python 路径，将 `base` 指向本任务独立输出目录的绝对路径。每个源片创建新目录，已有同名目录时拒绝覆盖。

```python
from pipeline.engines.blender_eval.pilot import generate

source_id = "veval_v1_degrip_metal_pos"
for index in generate(source_id, base):
    print(index)
```

生成器在临时场景逐帧推进 Bullet，将每个时刻的世界变换记录到内存，以非刚体网格重放，防止单帧渲染重置物理缓存。标线使用上段的局部坐标。相机及灯光保持原配置。短片逐帧渲染运动区，长片在慢加载区用相邻关键帧线性混合。载荷为定性设定。

在常规 Python 中安装 Pillow 并让 PATH 包含 ffmpeg、ffprobe。传入 Path 类型的 `base`。以下代码只调用独立采样与标签函数核对截点，需将下游仓库的 `script/` 加入 Python 路径。

```python
from pipeline.schema.samplers import build_eval_plan
from pipeline.export.pilot import encode, inspect_pilot
from streaming_data.sampler import sample_streaming_frame_indices
from streaming_data.derive_labels import derive_streaming_target

s = next(x for x in build_eval_plan() if x.source_id == source_id)
frames, dest = base / source_id, base / "delivery"
pts = encode(s, frames, dest)
# 此处查看最终 MP4。A11 正例须另传 visible_frames，填入实际看见滑移的帧号。
row, entry, checks = inspect_pilot(
    s, frames, dest, sample_streaming_frame_indices, derive_streaming_target
)
```

交付包使用 videos、metadata、curves 及逐源 timelines。按稳定 ID 排序，将各 entry 分别序列化为单行 JSON 汇总到 streaming_timelines.jsonl。交接标线计数按场景中启用渲染的对象统计，不能替代像素检查。首个可见断口仍需逐片记录。技术预检与样片交付均不代表标签确认或收录授权。

# 双批虚拟视频管线 · Phase 2 测评源片预检与候选交付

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

生成器在临时场景逐帧推进 Bullet，将每个时刻的世界变换记录到内存，以非刚体网格重放，防止单帧渲染重置物理缓存。标线使用上段的局部坐标。相机及灯光保持原配置。事件前至少 3 秒起逐帧渲染运动区。长片及低应变试样在慢加载区允许相邻关键帧线性混合，跨度至多 10 帧，夹具投影位移至多 1 像素。载荷为定性设定。

在常规 Python 中安装 Pillow 并让 PATH 包含 ffmpeg、ffprobe。传入 Path 类型的 `base`。以下代码只调用独立采样与标签函数核对截点，需将下游仓库的 `script/` 加入 Python 路径。

```python
from pipeline.schema.samplers import build_eval_plan
from pipeline.export.pilot import encode, inspect_pilot
from streaming_data.sampler import sample_streaming_frame_indices
from streaming_data.derive_labels import derive_streaming_target

s = next(x for x in build_eval_plan() if x.source_id == source_id)
frames, dest = base / source_id, base / "delivery"
pts = encode(s, frames, dest)
# 此处查看最终 MP4。A07、A09、A10 及 A11 正例须另传 visible_frames，填入实际核对的帧号。
row, entry, checks = inspect_pilot(
    s, frames, dest, sample_streaming_frame_indices, derive_streaming_target
)
```

交付包使用 videos、metadata、curves 及逐源 timelines。按稳定 ID 排序，将各 entry 分别序列化为单行 JSON 汇总到 streaming_timelines.jsonl。交接标线计数按场景中启用渲染的对象统计，不能替代像素检查。首个可见断口仍需逐片记录。技术预检与样片交付均不代表标签确认或收录授权。

### 36 条候选源片

按 `build_eval_plan()` 遍历全部稳定 ID。不得覆盖已送审 MP4。在上面的核验步骤记录可见证据时，A09 负例确认表面划痕，A10 负例确认快断或毛束，A10 正例检查可见碎片及落点。A07 记录层间张开与横向断开，两者有不同的时钟。A14 遮挡期间须保留不可判定区间。将逐片观察填入元数据 `observations.decoded_review`，明确画面首个可辨认帧与模型时刻，更新未知项。用户对画面和标签的验收保持待审。

常规 Python 还需安装 NumPy。以下代码在已完成逐源核对、取得独立复核意见后运行。输出目录为本次任务的候选目录，已有同名汇总文件时拒绝覆盖。

```python
from pipeline.schema.samplers import eval_pairs
from pipeline.export.eval_review import candidate_package, contact_sheet, review_frames

(dest / "contacts").mkdir(exist_ok=True)
for source in build_eval_plan():
    key = source.source_id
    cuts = [p.end_frame for p in eval_pairs() if key in (p.positive, p.negative)]
    contact_sheet(source, dest / "videos" / (key + ".mp4"),
                  dest / "contacts" / (key + ".jpg"), review_frames(source, cuts))

manifest = candidate_package(dest, sample_streaming_frame_indices, derive_streaming_target)
```

每张拼图按匹配截点的 12+4 采样顺序排列，独立源使用末帧截点。17 对视频取首帧全画面灰度结构相似度，并从事件开始按固定区域内灰度差至少 40 的像素数选峰值，记录峰值处的区域结构相似度。窗口为无重叠 8×8，峰值并列时取最早帧。区域坐标及帧号写入 `pair_measurements.json`。碎片终态支撑检查使用网格相交或近邻连通关系，不能作为接触力证据。

候选清单带有 `released=false`。保留预设的 7 个现有配对和 10 个待启用配对，未向下游传送或启用任何数据。

为避免圆棒端面投影相互遮挡，八条圆棒源片同组使用相同的短续行规则。断后在 0.6 秒内平滑增加 2.9% 自由段长度的夹具行程，残段和标线随夹具移动，续行不增加材料应变与载荷。该行程是模拟参数。用末帧两段网格投影的最近边缘检查净空，至少 2 像素。单侧、双侧起裂在远景中可能难以辨认，保留为建模设定。

分层组用 E11 将分层时点提前到主裂纹前 0.2 秒。加载曲线先阶降，再短暂恢复，最后断开卸载。配对两侧的主裂纹时刻 G3、扩展帧数 E8 和断开时刻 G4 不变。层间张开量用于观察，不用于估算实测局部应变。

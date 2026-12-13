# 双批虚拟视频管线 · Phase 2 非渲染预检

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

## 进入实际渲染前

按[实施计划 §8](../docs/dual-batch-virtual-video-plan.md)核对纯真实 Fold 0 流式基线归档并完成共享资源占用登记。当前命令行不提供产片入口。下一步先跑单源，核验真实解码时刻、逐帧几何、曲线同步、最终画面与下游接口，再推进六条先导片。正式清单、标签和用户验收仍需另行办理。

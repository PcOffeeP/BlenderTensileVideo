"""Render the authored .blend scenes at native frame rate, skipping the verified terminal hold."""
import bpy, json, traceback, time
from model import CASES, HERE, FPS
CACHE=HERE.parent/'cache'
def render(cid,start=0,stop=None):
    c=CASES[cid];folder=CACHE/cid;frames=folder/'frames';frames.mkdir(exist_ok=True)
    with bpy.data.libraries.load(str(folder/(cid+'.blend')),link=False) as (source,target):target.scenes=source.scenes[:1]
    sc=target.scenes[0]
    try:
        sc.frame_start=start;sc.frame_end=stop if stop is not None else c['t']*FPS+(13 if c['behavior']=='elastic' else 0)
        sc.render.filepath=str(frames/'f');sc.render.use_overwrite=True
        bpy.ops.render.render(animation=True,scene=sc.name)
        assert (frames/f'f{sc.frame_end:04d}.png').is_file()
    finally:
        objects=list(sc.objects);bpy.data.scenes.remove(sc)
        for ob in objects:
            if ob.users==0:bpy.data.objects.remove(ob)

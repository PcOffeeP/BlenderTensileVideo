"""Render the selected 24 independent scene states. Set VS_OUTPUT to an existing directory."""
import os, sys, subprocess, json, hashlib
from pathlib import Path
import numpy as np
from PIL import Image
from model import unit, FPS, FRAMES, GRIP, END
from expansion_cases import CASES,JAWS,NAMES
from expansion_mesh import specimen,build_grip,position,last_motion
import expansion_shading as draw
OUT=Path(os.environ['VS_OUTPUT'])
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def camera(c):
    pitch=.085 if c['section']=='tube' else .025
    yaw=.24 if c['section'] in ('flat','square','rib') else -.18
    view=unit(np.array([yaw,-1.,pitch]))
    right=unit(np.cross([0,0,1],view));up=np.cross(view,right)
    if c['axis']=='horizontal':right,up=up,-right
    mid=.48 if c['behavior'] in ('neck','neck_hold','root','slip','elastic','load_hold') else .12
    if c['id']=='v2_film_slip' or c['id']=='v2_film_root':mid=.68
    scale=8.4 if mid>.40 else 7.40
    return np.stack((right,-up,view)),np.array([0,0,mid]),scale
def seam_indices(rest,flags,c):
    seams=[]
    for side in [-1,1]:
        mask=(flags==side)&np.isclose(rest[:,2],c['z'],atol=1e-9)
        ids=np.flatnonzero(mask);keys,idx=np.unique(np.round(rest[ids,:2],6),axis=0,return_index=True)
        seams.append((keys,ids[idx]))
    assert np.array_equal(seams[0][0],seams[1][0]),c['id']
    return seams[0][1],seams[1][1]
def render(cid,preview=False):
    c=CASES[cid];rest,tri,col,gloss,side=specimen(c);ax,center,scale=camera(c)
    bg=draw.background(c);depth=np.full((draw.W,draw.W),-1e8,'f')
    lo=build_grip(c,-1);hi=build_grip(c,1)
    def paint(v,t,col,g,im,db):draw.raster(v,t,col,g,ax,center,scale,im,db)
    paint(*lo,bg,depth)
    a,b=seam_indices(rest,side,c)
    base,_=position(c,rest,side,0);za=rest[:,2]
    embed=[np.abs(za-s*END)<.005 for s in [-1,1]]
    clip=OUT/(cid+'.mp4');last=last_motion(c);event=c['t']*FPS
    keyframes=sorted({0,event-1,event,min(event+12,287),last,287})
    fps=FPS;engine=None
    if not preview:
        engine=subprocess.Popen(['ffmpeg','-v','error','-y','-f','rawvideo','-pix_fmt','rgb24','-s',f'{draw.W}x{draw.W}','-r',str(fps),'-i','-','-vf','scale=900:900:flags=lanczos','-c:v','libx264','-crf','15','-threads','2','-preset','veryfast','-pix_fmt','yuv420p','-movflags','+faststart',str(clip)],stdin=subprocess.PIPE)
    full=None;first=None;max_slip=0;min_gap=1e9;metrics={}
    last_pose=None;last_img=None
    for f in (keyframes if preview else range(FRAMES)):
        if last_pose is None or f<=last:
            vv,lift=position(c,rest,side,f);last_pose=vv,lift
            im=bg.copy();db=depth.copy()
            paint(hi[0]+[0,0,lift],*hi[1:],im,db);paint(vv,tri,col,gloss,im,db)
            last_img=im.tobytes()
        else:vv,lift=last_pose
        if engine:engine.stdin.write(last_img)
        gap=vv[b,2]-vv[a,2]
        mn=float(gap.min());mx=float(gap.max());min_gap=min(min_gap,mn)
        if first is None and mx>1e-5:first=f
        if full is None and mn>1e-5:full=f
        errors=[float(np.max(np.abs(vv[idx]-base[idx]-[0,0,d]))) for idx,d in zip(embed,[0,lift])]
        max_slip=max(max_slip,errors[0] if c['behavior']=='slip' else max(errors))
        if f in keyframes:
            metrics[str(f)]={'seam_min':round(mn,6),'seam_max':round(mx,6),'upper_jaw_travel':round(lift,6),'upper_end_relative_travel':round(float(np.mean(vv[embed[1],2]-base[embed[1],2])-lift),6),'upper_embed_overlap_axial':round(float(vv[embed[1],2].max()-GRIP-lift),6),'seam_positive_fraction':float((gap>1e-5).mean())}
            if preview:Image.frombytes('RGB',(draw.W,draw.W),last_img).resize((350,350)).save(OUT/(cid+f'.{f:03}.jpg'))
    if engine:
        engine.stdin.close();assert engine.wait()==0
        assert min_gap>=-1e-5 and max_slip<1e-5,(cid,min_gap,max_slip)
        mode=c['behavior']
        if mode in ('slip','neck_hold','load_hold'):assert first is None
        elif mode=='partial':assert first==event and full is None
        else:assert full==(event+12 if mode=='tow' else event+20 if cid=='v2_alumina_through' else event),(cid,first,full)
        if mode=='slip':assert metrics['287']['upper_embed_overlap_axial']<0
        ref=Path(__file__).resolve().parent
        result='局部破坏但仍连接' if mode=='partial' else '未呈现破坏' if full is None else '完全断裂'
        categ='韧性断裂' if mode=='neck' else '脆性断裂' if full and c['family']=='陶瓷' else '不适用' if first is None else '无法确认'
        labels={'材料类别':c['family'],'断裂结果':result,'单一主要破坏类别':categ,'断裂位置':'夹口根部' if mode=='root' else '标距内' if first is not None else '不适用','夹持异常':'未夹紧' if mode=='slip' else '无','拍摄异常':'无'}
        record=dict(id=cid,status='candidate_awaiting_user_visual_and_label_review',configuration=c,source={'type':'独立合成材料与机构设定','source_video_inputs':[],'design':'docs/DESIGN.md','units':'作者模型单位','unknowns':'未标定真实材料参数、夹紧载荷和应力；颜色及破坏时刻为作者设定。','gauge':'初始轴向材料坐标 −1 到 +1；夹具入口 ±1.68。'},generation={'renderer':'CPU 三角网格正交光栅，逐帧求值；沿用原批次的网格生成及夹具函数。','geometry':'试样在断面处以成对重合的材料界面表达连通；双侧局部裂口保留中央吻合面。干束以并行子束及端部灌封表达。','jaw':JAWS[c['jaw']],'screen_axis':c['axis'],'mode':NAMES[mode],'hashes':{n:sha(ref/n) for n in ['expansion_render.py','expansion_cases.py','expansion_mesh.py','expansion_shading.py','model.py','raster.c']}},geometry_and_event_checks={'first_crack_frame':first,'loss_of_connection_frame':full,'post_motion_stops_frame':last,'max_gripped_end_error':max_slip,'frames_zero_based':True,'measurements':metrics},expected_labels=labels,visual_review='待用户确认',label_review={k:'待用户确认' for k in labels},encoded={'path':clip.name,'sha256':sha(clip),'width':900,'height':900,'fps':24,'frames':288,'seconds':12})
        clip.with_suffix('.json').write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
        print(cid,first,full,flush=True)
if __name__=='__main__':render(sys.argv[1],len(sys.argv)>2)

"""Inclined single-axis tensile scenes. Build and verify with the previous batch's mesh library."""
import json, os, subprocess, sys
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import numpy as np
from expansion_cases import case, JAWS
from expansion_render import seam_indices, sha
from expansion_mesh import specimen, build_grip, position, last_motion
from model import GRIP, END, FPS, FRAMES, unit, smooth
import expansion_shading as draw

HERE=Path(__file__).resolve().parent
OUT=Path(os.environ['VS_OUTPUT'])
LEVELS=(1.75,2.45,3.40)
# Minimum free-section width and clamped-end width are independent of the housing.
MATERIALS=[
 ('ti','金属','退火态工业纯钛','缩径圆棒','round','collet','brush','B7B9C4',.68,.84,.68,'neck','green',7, .09,'https://www.atimaterials.com/Products/Documents/datasheets/titanium/commerciallypure/ati_cp1_cp2_cp3_cp4_tds_en1_v1.pdf'),
 ('rubber','高分子','硫化天然橡胶','宽肩哑铃胶片','flat','air','matte','C37A49',.82,1.10,.19,'elastic','slate',9,-.14,'https://store.astm.org/d0412-98ar02e01.html'),
 ('lvl','复材','顺纹单板层积材','纵纹矩形层积条','square','wide','woodgrain','BD925E',.91,.91,.36,'snap','green',8,.18,'https://www.fpl.fs.usda.gov/documnts/fplgtr/fplgtr113/ch11.pdf'),
 ('phenolic','复材','纸基酚醛层压板','带端贴片的厚板','flat','wedge','paperplies','9D5239',1.05,1.05,.34,'snap','cream',7,-.13,'https://www.norplex-micarta.com/grades/np610/'),
 ('glasscer','陶瓷','可加工微晶玻璃','承肩带头圆棒','button','seat','porcelain','E9E5DF',.65,.89,.65,'snap','slate',9,.06,'https://www.corning.com/media/worldwide/csm/documents/71759a443535431395eb34ebead091cb.pdf'),
 ('pet','高分子','着色聚酯复丝束','七股平行子束','tow','socket','fiber','986C9D',.687,.74,.12,'tow','cream',8,-.11,'https://store.astm.org/standards/d2256')]
ANGLES=[(20,45,-70),(-20,-45,70),(-45,70,20),(45,-70,-20),(70,-20,-45),(-70,20,45)]
CASES={}
for i,(key,family,name,profile,section,jaw,surface,color,w,end,d,behavior,frame,t,z,source) in enumerate(MATERIALS):
    combos=list(zip(ANGLES[i],range(3)))
    if key=='ti': combos+=[(20,1),(70,1),(45,0),(45,2)]
    for angle,k in combos:
        cid=f'i3_{key}_{"p" if angle>0 else "m"}{abs(angle)}_{k+1}'
        c=case(cid,family,name,profile,section,jaw,surface,color,w,end,d,behavior,'inclined',frame,t,z)
        c.update(id=cid,material_key=key,angle_deg=angle,width_ratio=LEVELS[k],reference=source)
        if key=='rubber':c['amplitude']=.54
        if key=='pet':c['amplitude']=.11
        if key=='lvl':c['amplitude']=.014
        if key=='phenolic':c.update(amplitude=.020,tabs=True)
        CASES[cid]=c

def mesh(c):
    v,t,color,g,side=specimen(c)
    x,y,z=v.T
    if c['material_key']=='lvl':
        # Parallel veneers; sweeping longitudinal grain stays in material coordinates.
        wave=12*x+.23*np.sin(2.8*z+3*x)+.11*np.sin(4*z+9*x)
        grain=(.10*np.sin(2*np.pi*wave)+.045*np.sin(3*np.pi*wave))
        color*=(1+grain)[:,None]
        on_edge=abs(x)>.46*c['width']
        color[on_edge]*=(.84+.12*np.cos(y[on_edge]/c['depth']*8*np.pi))[:,None]
    if c['material_key']=='phenolic':
        # Draw ply edges on the thickness faces; the front face has a resin finish.
        edge=(abs(x)>.46*c['width'])&(abs(z)<1.18)
        color[edge]*=(.85+.24*np.cos(y[edge]/c['depth']*10*np.pi))[:,None]
    return v,t,color,g,side

def yarn_socket(c,sign):
    from model import Surface, grid_faces, sleeve, block
    surf=Surface()
    tau=np.linspace(0,2*np.pi,41)
    circle=np.column_stack((np.cos(tau),np.sin(tau)))
    square=circle/np.max(abs(circle),axis=1)[:,None]
    def connect(a,za,b,zb,color):
        rows=[np.column_stack((xy,np.full(len(xy),z))) for xy,z in [(a,za),(b,zb)]]
        surf.add(np.vstack(rows),grid_faces(2,len(a)),color)
    # Seven adjacent cells form a rectangular potting plug with an elliptical
    # passage exactly matching each embedded yarn, from the lip to its end.
    for center_x in np.arange(-3,4)*.10:
        hole=circle*[.0435,.0435*.74]+[center_x,0]
        cell=square*[.05,.09]+[center_x,0]
        connect(hole,GRIP,cell,GRIP,'AF8E6E')
        connect(hole,GRIP,hole,END,'AF8E6E')
        connect(hole,END,cell,END,'AF8E6E')
    r=np.array([[-1,-1],[1,-1],[1,1],[-1,1],[-1,-1]])
    plug=r*[.35,.09];outside=r*[.51,.25]
    connect(plug,GRIP,plug,END,'647680')
    connect(plug,GRIP,outside,GRIP,'BAC1C1')
    connect(outside,GRIP,outside,2.36,'8797A1')
    block(surf,0,2.27,1.02,.20,-.25,.25,'637D88',.01)
    block(surf,0,2.47,1.16,.25,-.28,.28,'61737D')
    sleeve(surf,.25,2.55,3.00,'8898A0');sleeve(surf,.32,2.76,2.89,'495B67')
    sleeve(surf,.19,2.94,5.8,'BDCBD1')
    v,t,col,g=surf.finish();v[:,2]*=sign
    return v,t,col,g

def grips(c,sign,sw):
    v,t,col,g=yarn_socket(c,sign) if c['jaw']=='socket' else build_grip(c,sign)
    roundjaw=c['jaw'] in ('collet','seat')
    # Preserve the complete socket and button head clearance. Change only the external housing.
    fixed=c['end']/2+(.026 if c['jaw']=='seat' else 0.)
    distance=np.hypot(v[:,0],v[:,1]) if roundjaw else np.abs(v[:,0])
    band=abs(v[:,2])<2.81
    outer=max(distance[band])
    stretch=(c['width_ratio']*sw/2-fixed)/(outer-fixed)
    assert stretch>0
    shell=np.maximum(distance-fixed,0)
    s=1+(stretch-1)*shell/np.maximum(distance,1e-9)*(1-smooth((abs(v[:,2])-2.8)/.26))
    if roundjaw:v[:,:2]*=s[:,None]
    else:v[:,0]*=s
    return v,t,col,g

def camera(c):
    theta=np.deg2rad(c['angle_deg'])
    yaw=.34 if c['section'] in ('square','flat') else -.19
    view=unit(np.array([yaw,-1.,0.]))
    right=unit(np.cross([0,0,1],view));up=np.cross(view,right)
    a,b=np.sin(theta),np.cos(theta)
    return np.stack([a*right+b*up,b*right-a*up,view]),np.array([0,0,.65 if c['behavior']=='elastic' else .33 if c['behavior']=='neck' else .13]),8.35

def widths(v,lo,c):
    gauge=v[abs(v[:,2])<.1]
    return float(np.ptp(gauge[:,0])),float(np.ptp(lo[abs(lo[:,2])<=2.8,0]))

def render(cid):
    c=CASES[cid];v,tris,colors,gloss,side=mesh(c);sw=np.ptp(v[abs(v[:,2])<.1,0])
    lower=grips(c,-1,sw);upper=grips(c,1,sw)
    sw,jw=widths(v,lower[0],c);ratio=jw/sw
    assert abs(ratio-c['width_ratio'])<.009,(cid,ratio)
    axes,origin,scale=camera(c);dim=draw.W
    bg=draw.background(c);dep=np.full((dim,dim),-1e8,'f')
    def paint(parts,img,depth):draw.raster(*parts,axes,origin,scale,img,depth)
    paint(lower,bg,dep)
    low,high=seam_indices(v,side,c);base,_=position(c,v,side,0)
    anchors=[np.isclose(v[:,2],x*END) for x in [-1,1]]
    path=OUT/(cid+'.mp4');end=last_motion(c);event=c['t']*FPS
    args=['ffmpeg','-loglevel','error','-y','-f','rawvideo','-pix_fmt','rgb24','-s','900x900','-r','24','-i','-','-c:v','libx264','-threads','2','-crf','15','-preset','veryfast','-pix_fmt','yuv420p','-movflags','+faststart',str(path)]
    encoder=subprocess.Popen(args,stdin=subprocess.PIPE)
    first=loss=None;maxerr=0.;notes={}
    for f in range(FRAMES):
        if f<=end:
            vv,travel=position(c,v,side,f)
            im=bg.copy();db=dep.copy()
            paint((upper[0]+[0,0,travel],*upper[1:]),im,db);paint((vv,tris,colors,gloss),im,db)
            pixels=im.tobytes()
        encoder.stdin.write(pixels)
        gap=vv[high,2]-vv[low,2]
        assert gap.min()>-1e-6
        if gap.max()>1e-5 and first is None:first=f
        if gap.min()>1e-5 and loss is None:loss=f
        for mask,shift in zip(anchors,[0,travel]):
            maxerr=max(maxerr,float(np.max(abs((vv-base)[mask]-[0,0,shift]))))
        if f in (0,event-1,event,event+12,end,287):
            notes[f]=dict(stroke=round(travel,6),minimum_gap=round(float(gap.min()),6),maximum_gap=round(float(gap.max()),6))
    encoder.stdin.close();assert encoder.wait()==0
    assert first==event and loss==event+(12 if c['behavior']=='tow' else 0) and maxerr<1e-6
    failure={'neck':'韧性断裂','elastic':'半脆半韧断裂','snap':'脆性断裂','tow':'无法确认'}[c['behavior']]
    if c['family']=='复材':failure='无法确认'
    labels=dict(材料类别=c['family'],断裂结果='完全断裂',单一主要破坏类别=failure,断裂位置='标距内',夹持异常='无',拍摄异常='无')
    record=dict(id=cid,status='candidate_awaiting_user_visual_and_label_review',configuration=c,
      source=dict(material_reference=c['reference'],source_video_inputs=[],scope='材料或试样结构参照；颜色、变形量、断口路径、时间与装夹为独立合成设定。未标定试验力或强度。'),
      generation=dict(renderer='逐帧三维网格 CPU 光栅',jaw=JAWS[c['jaw']],angle_definition='从画面水平向右起算，正角向右上、负角向右下；固定相机、材料轴向单轴加载。',width_definition='初态模型中夹具体最大横向外宽（不含接杆）除以标距中心横向宽度，圆棒取直径，复丝取束包络。',width_model=dict(jaw=jw,specimen=sw,ratio=ratio),hashes={n:sha(HERE/n) for n in ['inclined.py','model.py','cases.json','expansion_cases.py','expansion_mesh.py','expansion_render.py','expansion_shading.py','raster.c']}),
      geometry_and_event_checks=dict(first_crack_frame=first,loss_of_connection_frame=loss,post_motion_stops_frame=end,zero_based_frames=True,max_gripped_end_error=maxerr,measurements=notes),expected_labels=labels,visual_review='待用户确认',label_review={k:'待用户确认' for k in labels},encoded=dict(path=path.name,sha256=sha(path),width=900,height=900,fps=FPS,frames=FRAMES,seconds=12))
    path.with_suffix('.json').write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
    print(cid,round(ratio,3),flush=True)

if __name__=='__main__':
    if sys.argv[1:]:render(sys.argv[1])
    else:
        import multiprocessing as mp
        with ProcessPoolExecutor(5,mp_context=mp.get_context('fork')) as pool:list(pool.map(render,CASES))

"""Decode and measure the inclined scenes and build the synchronized review film."""
import json,os,subprocess,sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import numpy as np
from PIL import Image,ImageDraw,ImageFont
from inclined import CASES, MATERIALS, OUT, camera, mesh, grips, sha
from expansion_mesh import position
from expansion_render import seam_indices
from expansion_review import probe,frames_at,joins_edges
from expansion_cases import JAWS,NAMES
import expansion_shading as draw
WORK=Path(os.environ['VS_REVIEW'])
def run(args):subprocess.run(args,check=True)
def screen(v,axes,origin,scale):
    return (v-origin)@axes[:2].T*900/scale+450

def check(cid):
    c=CASES[cid];p=OUT/(cid+'.mp4');rec=json.loads(p.with_suffix('.json').read_text())
    st=probe(p)['streams'][0]
    assert (st['width'],st['height'],st['r_frame_rate'],int(st['nb_frames']),float(st['duration']),st['codec_name'])==(900,900,'24/1',288,12.,'h264')
    g=rec['geometry_and_event_checks'];loss=g['loss_of_connection_frame'];event=g['first_crack_frame']
    ims=frames_at(p,[0,event-1,287,*range(loss-1,loss+9)])
    bg=draw.background(c).astype('int16')
    ax,center,scale=camera(c)
    axis=ax[:2,2];across=np.array([-axis[1],axis[0]])
    def mask(im):return np.max(np.abs(im.astype('int16')-bg),axis=2)>16
    mask0=mask(ims[0])
    def sample(fg,xy,vv,uu):
        pts=xy+vv[:,None,None]*axis+uu[None,:,None]*across
        x,y=np.rint(pts).astype(int).transpose(2,0,1)
        return fg[y,x]
    def station(z):return screen(np.array([0.,0.,z]),ax,center,scale)
    centers=[]
    for z in [-3.55,3.55]:
        # Measure the midline of the two rods independently in the decoded image.
        u=np.arange(-47,48);sel=sample(mask0,station(z),np.arange(-4,5),u).mean(axis=0)>.55
        centers.append(station(z)+np.mean(u[sel])*across)
    delta=centers[1]-centers[0]
    actual=float(np.degrees(np.arctan2(-delta[1],delta[0])))
    assert abs(actual-c['angle_deg'])<.55,(cid,actual)
    # Cross-axis span of the housing and gauge in the encoded first frame.
    u=np.arange(-225,226)
    def span(z0,z1):
        far=sample(mask0,station(z0),np.arange(0,(z1-z0)*900/scale,1),u)
        ids=u[far.sum(axis=0)>=2]; return int(ids[-1]-ids[0]+1)
    gp=span(-2.80,-1.68);sp=span(-.25,.25)
    v,_,_,_,side=mesh(c);lo,hi=seam_indices(v,side,c)
    sw=rec['generation']['width_model']['specimen']
    jaw=grips(c,1,sw)[0];jaw=jaw[np.abs(jaw[:,2])<=3.04]
    _,maxtravel=position(c,v,side,287)
    for points in [jaw+[0,0,maxtravel],jaw*[1,1,-1],v]:
        pix=screen(points,ax,center,scale)
        assert pix.min()>10 and pix.max()<890,(cid,pix.min(),pix.max())
    # Rectify the observation window along the true loading axis before testing continuity.
    visible=None
    for f in [event-1,*range(loss,loss+9)]:
        vv,_=position(c,v,side,f)
        pts=screen(vv[np.r_[lo,hi]],ax,center,scale)
        mid=(pts.max(0)+pts.min(0))/2
        w=int(np.ceil(max(abs((pts-mid)@across))))+9
        h=int(np.ceil(max(abs((pts-mid)@axis))))+10
        roi=sample(mask(ims[f]),mid,np.arange(-h,h+1),np.arange(-w,w+1))
        bridged=joins_edges(roi)
        if f==event-1:assert bridged,(cid,'missing intact section')
        elif not bridged and roi[0].sum()>=3 and roi[-1].sum()>=3:
            visible=f;break
    assert visible is not None,(cid,'missing visible gap')
    g['first_visible_full_separation_frame']=visible
    rec['encoded'].update(full_decode=True,measured_angle_deg=round(actual,3),
        projected_jaw_width_px=gp,projected_gauge_width_px=sp,projected_width_ratio=round(gp/sp,3),
        visibility_method='从实际成片测量两接杆中心、初始夹具及标距横宽；沿加载轴校正断口观察窗，比较材料像素是否仍跨越观察窗。')
    rec['generation']['review_sha256']=sha(Path(__file__).resolve())
    p.with_suffix('.json').write_text(json.dumps(rec,ensure_ascii=False,indent=2)+'\n')
    tile=Image.new('RGB',(720,180))
    for j,f in enumerate([0,event-1,visible,287]):
        tile.paste(Image.fromarray(ims[f]).resize((180,180),Image.Resampling.LANCZOS),(j*180,0))
    tile.save(WORK/(cid+'.jpg'),quality=88)
    return cid,rec['encoded']['projected_width_ratio'],visible

chapters=[
 ('固定夹具占宽，只改加载轴倾角',['i3_ti_p20_2','i3_ti_p45_2','i3_ti_p70_2']),
 ('固定 +45° 镜头，只改夹具外宽',['i3_ti_p45_1','i3_ti_p45_2','i3_ti_p45_3'])]
for key,_,name,*_ in MATERIALS:
    chapters.append((name,[k for k in CASES if CASES[k]['material_key']==key][:3]))
def title(draw,xy,string,size,color='#15373B'):
    font=ImageFont.truetype('/System/Library/Fonts/STHeiti Medium.ttc',size);draw.text(xy,string,font=font,fill=color,anchor='lt')
def chapter(i):
    name,keys=chapters[i]
    can=Image.new('RGB',(1920,900),'#F2F1EA');d=ImageDraw.Draw(can)
    title(d,(44,28),'拉伸试验   /   倾斜视角与装夹比例',27,'#266F69')
    title(d,(43,85),name,49)
    title(d,(1715,38),f'{i+1:02d} / 08',32)
    d.line((44,158,1876,158),fill='#A4B7B0',width=2)
    labels=[c for c in map(CASES.get,keys)]
    for j,c in enumerate(labels):
        x=38+j*628
        title(d,(x,184),f"{c['angle_deg']:+}°    ·    {c['width_ratio']:.2f} 倍",34)
        title(d,(x,235),c['profile']+'  /  '+JAWS[c['jaw']],22,'#266F69')
    title(d,(40,854),'角度从画面水平向右起算。倍数为夹具外宽除以试样标距中心宽度。',23)
    image=WORK/f'inc-layout-{i}.png';can.save(image)
    args=['ffmpeg','-v','error','-y','-filter_complex_threads','3','-loop','1','-framerate','24','-i',str(image)]
    for k in keys:args+=['-threads','1','-i',str(OUT/(k+'.mp4'))]
    filt=';'.join(f'[{j+1}:v]scale=566:566[v{j}]' for j in range(3))+';[0:v][v0]overlay=38:275[t1];[t1][v1]overlay=666:275[t2];[t2][v2]overlay=1294:275[m]'
    run(args+['-filter_complex',filt,'-map','[m]','-frames:v','288','-c:v','libx264','-threads','3','-preset','veryfast','-crf','16','-pix_fmt','yuv420p',str(WORK/f'inc-chapter-{i}.mp4')])
def assemble():
    assert {k for _,ks in chapters for k in ks}==CASES.keys()
    with ThreadPoolExecutor(3) as pool:list(pool.map(chapter,range(8)))
    lst=WORK/'inc-concat.txt';lst.write_text(''.join(f"file 'inc-chapter-{i}.mp4'\n" for i in range(8)))
    fm=WORK/'inc-meta.txt';meta=[';FFMETADATA1','title=倾斜视角与装夹比例']
    for i,(name,_) in enumerate(chapters):
        meta+=['[CHAPTER]','TIMEBASE=1/1000',f'START={12000*i}',f'END={12000*(i+1)}','title='+name]
    fm.write_text('\n'.join(meta)+'\n')
    out=WORK/'Tensile-Inclined-22.mp4'
    run(['ffmpeg','-v','error','-y','-f','concat','-safe','0','-i',str(lst),'-i',str(fm),'-map','0:v','-map_metadata','1','-map_chapters','1','-c','copy','-movflags','+faststart',str(out)])
    info=probe(out);assert len(info['chapters'])==8 and int(info['streams'][0]['nb_frames'])==2304 and float(info['streams'][0]['duration'])==96
    run(['ffmpeg','-v','error','-xerror','-i',str(out),'-f','null','-'])
if __name__=='__main__':
    if sys.argv[1:]==['assemble']:assemble()
    else:
        with ThreadPoolExecutor(4) as pool:
            for row in pool.map(check,CASES):print(*row,flush=True)

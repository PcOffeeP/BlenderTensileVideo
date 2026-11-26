"""Encode the native frames and check the actual MP4 around the authored break."""
import hashlib, json, subprocess, csv, io
from collections import deque
from pathlib import Path
from PIL import Image
import numpy as np
from model import CASES, HERE, FPS, FRAMES, GRIP, END, HARDWARE, specimen
WORK=HERE.parent
def run(args):return subprocess.check_output(args)
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def probe(p):
    return json.loads(run(['ffprobe','-v','error','-show_streams','-show_chapters','-of','json',str(p)]))
def image_at(p,f):
    data=run(['ffmpeg','-v','error','-i',str(p),'-vf',f'select=eq(n\\,{f})','-frames:v','1','-f','image2pipe','-c:v','png','-'])
    return Image.open(io.BytesIO(data)).convert('RGB')
def joins_edges(mask):
    seen=set();q=deque()
    for x in np.flatnonzero(mask[0]):q.append((0,int(x)));seen.add((0,int(x)))
    while q:
        y,x=q.popleft()
        if y==len(mask)-1:return True
        for dy,dx in [(1,0),(-1,0),(0,-1),(0,1)]:
            a,b=y+dy,x+dx
            if 0<=a<mask.shape[0] and 0<=b<mask.shape[1] and mask[a,b] and (a,b) not in seen:
                q.append((a,b));seen.add((a,b))
    return False
def verify(c,clip):
    cid=c['id'];cache=WORK/'cache'/cid
    surf=np.load(cache/'surface.npz')
    positions=np.load(cache/'evaluated.npy',mmap_mode='r')
    v,_,_,_,side=specimen(c)
    f_event=c['t']*FPS
    geom=json.loads((cache/'geometry.json').read_text())
    # Check every embedded surface vertex follows the actual translation of its own jaw.
    max_slip=0.
    for sign in [-1,1]:
        region=np.flatnonzero(v[:,2]*sign>GRIP+.01)
        init=positions[0,region]
        for f,xyz in enumerate(positions):
            shift=np.array([0,0,surf['lifts'][f] if sign==1 else 0])
            max_slip=max(max_slip,float(np.max(np.abs(xyz[region]-init-shift))))
    assert max_slip<2e-5
    # The collet is a polygonal bore. Bound its radial faceting relative to the cylinder.
    jaws=np.load(cache/'upper.npz')['verts']
    tips=jaws[np.isclose(jaws[:,2],GRIP)]
    if c['jaw']=='collet':
        r=c['end']/2;actual=min(np.linalg.norm(tips[:,:2],axis=1));contact=abs(actual-r)
        dim_error=r*(1-np.cos((np.pi/3-.066)/18))
    else:
        d=(c['depth']+(.13 if c.get('tabs') else 0))/2
        contact=abs(np.min(np.abs(tips[:,1]))-d);dim_error=0.
        assert max(tips[:,0])>=c['end']/2-1e-5
    assert contact<2e-6 and dim_error<.001
    # Test encoded pixels in a projected window covering the full specimen width at the seam.
    event_faces=np.isclose(v[:,2],c['z'])
    pos=positions[f_event,event_faces]-surf['center']
    pixels=np.stack((pos@surf['right'],-pos@surf['up']),1)*900/surf['scale']+450
    lo=np.floor(pixels.min(0)).astype(int)-[15,15];hi=np.ceil(pixels.max(0)).astype(int)+[15,15]
    records=[]
    for frame in [f_event-1,f_event,f_event+1]:
        a=np.asarray(image_at(clip,frame)).astype(int)
        bg=np.median(a[10:45,10:45],axis=(0,1))
        mask=np.max(abs(a-bg),axis=2)>13
        crop=mask[lo[1]:hi[1],lo[0]:hi[0]]
        if c['axis']=='horizontal':crop=crop.T
        supported=crop[0].sum()>4 and crop[-1].sum()>4
        records.append(dict(frame=frame,has_material_on_both_ends=bool(supported),projected_material_bridges_window=joins_edges(crop)))
    visible=next((r['frame'] for r in records if r['frame']>=f_event and r['has_material_on_both_ends'] and not r['projected_material_bridges_window']),None)
    assert records[0]['projected_material_bridges_window'],(cid,records)
    geom.update(maximum_embedded_region_slip=max_slip,opposed_jaw_surface_coordinate_error=contact,polygonal_bore_radial_tolerance=dim_error,first_resolved_full_gap_frame=visible,encoded_connectivity_window_xyxy=[*lo.tolist(),*hi.tolist()],encoded_pixel_checks=records)
    return geom

def finish(cid):
    c=CASES[cid];cache=WORK/'cache'/cid
    out=WORK/'clips';out.mkdir(exist_ok=True);clip=out/(cid+'.mp4')
    geom=json.loads((cache/'geometry.json').read_text());last=geom['post_motion_stops_frame']
    frames=cache/'frames'
    assert [p.name for p in sorted(frames.glob('f*.png'))]==[f'f{i:04d}.png' for i in range(last+1)]
    run(['ffmpeg','-v','error','-y','-framerate',str(FPS),'-i',str(frames/'f%04d.png'),'-vf',f'tpad=stop_mode=clone:stop={FRAMES-last-1}','-frames:v',str(FRAMES),'-c:v','libx264','-preset','veryfast','-crf','15','-threads','3','-pix_fmt','yuv420p','-movflags','+faststart',str(clip)])
    run(['ffmpeg','-v','error','-xerror','-i',str(clip),'-f','null','-'])
    info=probe(clip)['streams'][0];assert (info['nb_frames'],info['r_frame_rate'],info['width'],info['height'],float(info['duration']))==('288','24/1',900,900,12)
    g=verify(c,clip)
    g['author_gauge']='初始材料轴坐标内最接近 −1 和 +1 且位于区间内的同一对网格站位'
    g['connectivity']='断面两侧为相邻且边界重合的材料块。两侧同坐标截面顶点在分离帧之前吻合，分离帧出现正间隙。采用重合面接触判据。'
    g['jaw_check_scope']='逐帧核对两端嵌入区、端点与对侧夹具运动。检查平口接触面或筒夹内径及多边形近似误差。夹紧力、摩擦、应力与全模型三角面穿透未求解。'
    category='韧性断裂' if c['family']=='金属' else '脆性断裂' if c['family']=='陶瓷' else '无法确认'
    labels={'材料类别':c['family'],'断裂结果':'完全断裂','单一主要破坏类别':category,'断裂位置':'标距内','夹持异常':'无','拍摄异常':'无'}
    refs={'金属':['https://solidmechanics.org/Text/Chapter9_2/Chapter9_2.htm','docs/DESIGN.md §2.1'],'高分子':['https://store.astm.org/d0412-06.html','docs/DESIGN.md §2.1'],'复材':['https://store.astm.org/d3916-22.html' if cid=='c_glass' else 'https://store.astm.org/standards/d3039_d3039m'],'陶瓷':['https://store.astm.org/c1273-05.html','docs/DESIGN.md §2.1']}
    data=dict(id=cid,status='candidate_awaiting_user_visual_and_label_review',purpose='审核独立合成样式的外观、材料行为和可见标签',configuration=c,
      source=dict(type='independent_author_specification',video_inputs=[],material_identity='作者选定的材料状态及外观，不对应实测批号',design='docs/DESIGN.md v1.15',references=refs[c['family']],reference_scope='适用的试样或宏观行为背景。尺寸、表面、颜色、夹持和破坏时间由作者设定，未按该标准标定或验证具体配方。'),
      generation=dict(blender='5.2.1 LTS',render_engine='BLENDER_WORKBENCH',shape_keys='按初始材料坐标积分轴向伸长，横向按局部伸长调整，采用绝对形态键分段线性求值。弹性示例断后回缩时同步调整横截面。',screen_loading_axis=c['axis'],world_loading_axis='局部与世界 +Z；横向构图通过相机转向，未另模拟重力',moving_end='初始材料轴 +z 一端',grip=HARDWARE[c['jaw']],camera='固定正交，全程可见两端夹口及自由段，传力杆延伸出画。',first_frame=0,fps=FPS,authored_break_time_s=c['t'],source_blend_sha256=sha(cache/(cid+'.blend')),generator_hashes={f:sha(HERE/f) for f in ['model.py','cases.json','bake.py','native.py','finish.py']}),
      unknowns=['试样真实尺寸、材料牌号或配方及热处理细节、真实加载速度、夹紧力与强度曲线未知；画面使用模型单位。','复合材料的局部纤维损伤、层间脱粘与界面破坏机制没有建模。' if c['family']=='复材' else '宏观示意不确定微观失效机制。'],
      expected_labels=labels,label_review={k:'待用户确认' for k in labels},visual_review='待用户确认',usage_eligibility='仅供送审',geometry_and_event_checks=g,
      encoded=dict(path=clip.name,sha256=sha(clip),decode='全部帧通过',frames=FRAMES,width=900,height=900,fps=FPS,seconds=12))
    (out/(cid+'.json')).write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
    print(cid,g['first_resolved_full_gap_frame'],flush=True)

if __name__=='__main__':
    import sys
    for cid in sys.argv[1:] or CASES:finish(cid)

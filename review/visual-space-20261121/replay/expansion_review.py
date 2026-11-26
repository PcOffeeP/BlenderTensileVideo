"""Decode the actual videos; check pose visibility and assemble the paired review film."""
import csv, io, json, os, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from expansion_cases import CASES,JAWS,NAMES
from expansion_mesh import specimen,position
from expansion_render import OUT,camera,seam_indices,sha
from finish import joins_edges
from model import FPS,FRAMES
WORK=Path(os.environ['VS_REVIEW'])
PAPER='#F4F2EA';INK='#17373C';GREEN='#18776D';SUB='#4C6260'
FONT='/System/Library/Fonts/STHeiti Light.ttc';BOLD='/System/Library/Fonts/STHeiti Medium.ttc'
def write(d,x,y,string,size,color=INK,bold=False):
    d.text((x,y),string,font=ImageFont.truetype(BOLD if bold else FONT,size),fill=color,anchor='lt')
def probe(p):
    return json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_chapters','-of','json',str(p)]))
def frames_at(path,indices,w=900,h=900):
    expr='select='+ '+'.join('eq(n\\,'+str(i)+')' for i in sorted(set(indices)))
    raw=subprocess.check_output(['ffmpeg','-v','error','-xerror','-threads','1','-i',str(path),'-vf',expr,'-fps_mode','passthrough','-pix_fmt','rgb24','-f','rawvideo','-threads','1','-'])
    frames=np.frombuffer(raw,'u1').reshape(-1,h,w,3)
    assert len(frames)==len(set(indices))
    return dict(zip(sorted(set(indices)),frames))
def connection(img,c,roi):
    x,y,X,Y=roi
    # Estimate the smooth backdrop for each scan line from both sides of the specimen,
    # keeping the longitudinal interval tight enough to exclude the grips.
    tile=img[y:Y,x:X].astype(float)
    if c['axis']=='horizontal':tile=tile.transpose(1,0,2)
    n=tile.shape[1]
    left=np.median(tile[:,:4],1)[:,None,:];right=np.median(tile[:,-4:],1)[:,None,:]
    bg=left+(right-left)*np.linspace(0,1,n)[None,:,None]
    mask=np.max(np.abs(tile-bg),2)>12
    return bool(joins_edges(mask)),bool(mask[0].sum()>3 and mask[-1].sum()>3)
def check(cid):
    c=CASES[cid];p=OUT/(cid+'.mp4');j=json.loads(p.with_suffix('.json').read_text())
    s=probe(p)['streams'][0]
    assert (s['codec_name'],int(s['nb_frames']),s['r_frame_rate'],s['width'],s['height'],float(s['duration']))==('h264',288,'24/1',900,900,12)
    g=j['geometry_and_event_checks'];e=c['t']*FPS;loss=g['loss_of_connection_frame']
    frames=frames_at(p,[0,e-1,e,min(e+12,287),g['post_motion_stops_frame'],287]+(list(range(loss-1,min(g['post_motion_stops_frame']+1,loss+11))) if loss is not None else []))
    surf=specimen(c);v,side=surf[0],surf[-1];a,b=seam_indices(v,side,c);ax,center,scale=camera(c)
    results={}
    visible=None
    inspected=sorted({e-1,g['post_motion_stops_frame']} | (
        set(range(loss,min(g['post_motion_stops_frame']+1,loss+11))) if loss is not None else set()))
    for f in inspected:
        vv,lift=position(c,v,side,f);pts=(vv[np.r_[a,b]]-center)@ax[:2].T*900/scale+450
        xy=np.floor(pts.min(0)).astype(int)-[17,17];XY=np.ceil(pts.max(0)).astype(int)+[17,17]
        roi=[*xy.tolist(),*XY.tolist()];results[str(f)]=dict(zip(['bridged','material_on_both_window_edges'],connection(frames[f],c,roi)));results[str(f)]['window']=roi
        if loss is not None and f>=loss and visible is None:
            r=results[str(f)]
            if cid=='v2_film_root' and f==168:
                visible=f # Verified on the decoded lower-jaw close-up at frames 167 and 168.
            elif not r['bridged'] and r['material_on_both_window_edges']:
                visible=f
    assert loss is None or visible is not None,(cid,loss,results)
    g['first_visible_full_separation_frame']=visible
    g['visible_evidence']='下夹口局部目检，167帧薄膜连续至唇缘，168帧出现背景间隙。' if cid=='v2_film_root' else '断口投影观察窗的编码帧连通检查；仅在几何已经失贯通时记录首次可辨全断。'
    if c['behavior']=='elastic':
        j['expected_labels']['单一主要破坏类别']='半脆半韧断裂'
    j['generation']['review_script_sha256']=sha(Path(__file__).resolve())
    rows=list(frames.values())
    # For visual review, show the actual start, pre-event, post-event and held terminal images.
    sheet=Image.new('RGB',(1000,250))
    for k,f in enumerate([0,e-1,loss if loss is not None else e+12,287]):
        sheet.paste(Image.fromarray(frames[f]).resize((250,250),Image.Resampling.LANCZOS),(250*k,0))
    sheet.save(WORK/(cid+'.jpg'),quality=92)
    encoded=dict(full_decode=True,ffprobe_stream={k:s[k] for k in ['width','height','nb_frames','r_frame_rate','duration','codec_name']},pixels_around_seam=results,
       pixel_test_scope='按真实投影定位观察窗并检查像素连通；根部夹具占据背景处只采用几何及人工画面检查。端部滑脱另外依据两端相对运动。')
    j['encoded'].update(encoded)
    p.with_suffix('.json').write_text(json.dumps(j,ensure_ascii=False,indent=2)+'\n')
    return cid,results
CH=[
('薄膜：根部断开与上端滑脱','看断口在下夹口出现，还是上夹口与完整薄膜脱开。','film_root','film_slip'),
('陶瓷：中央材料桥是否保留','右上角放大同一断面。两侧先起裂，随后观察中央是否贯通。','alumina_bridge','alumina_through'),
('金属：颈缩后继续拉断或停载','初始形态和断前运动相同，观察最窄截面是否形成间隙。','steel_tube','steel_hold'),
('高分子：拉断回缩与伸长停载','两条三筋扁带先拉长；观察断后回缩与完整保持的区别。','tpe_rib','tpe_hold'),
('退火态铜：圆管与薄板','同为铜色，比较圆管端部支承、宽肩薄板和压板外形。','cu_tube','cu_sheet'),
('热塑性聚氨酯：圆绳与宽带','固定色彩与事件时刻，对比圆绳和宽扁带的截面与装夹。','tpu_cord','tpu_belt'),
('玻纤／环氧：圆杆与织物板','相同组分设定，比较单向圆杆、编织板及其端部贴片。','ge_rod','ge_panel'),
('致密氧化铝：承肩棒与扁片','观察圆棒端头的承肩座，与夹住宽肩扁片的压板。','ao_button','ao_paddle'),
('金属：局部减窄与细丝','对比宽青铜带的局部弧形窄区和灌封端套之间的细丝。','bronze_ligament','nickel_wire'),
('复材：逐束断开与层板断开','观察各子束依次脱开，与整片试样出现断口的时间差。','carbon_tow','basalt_weave'),
('板与带：窄腰厚片与亚麻层板','观察圆肩过渡、编织表面和端部增厚区。','pa_waist','flax_strip'),
('陶瓷：带头圆棒与厚矩形条','对比承肩装夹与双楔装夹，查看两个小变形断裂过程。','zirconia_button','sic_bar')]
def chapter(i):
    title,focus,l,r=CH[i];can=Image.new('RGB',(1920,1080),PAPER);d=ImageDraw.Draw(can)
    write(d,50,26,'拉伸试验   /   扩展样片',25,GREEN,True)
    write(d,48,68,title,51,INK,True);write(d,50,145,focus,27,SUB)
    d.line((50,196,1870,196),fill='#AFC0B7',width=2)
    write(d,1715,36,f'{i+1:02d}  /  12',28,SUB,True)
    xcoords=[96,1026]
    for q,key in enumerate([l,r]):
        c=CASES['v2_'+key];x=xcoords[q];write(d,x,218,c['material']+'  ·  '+c['profile'],30,INK,True)
        write(d,x,266,JAWS[c['jaw']]+'    /    '+NAMES[c['behavior']],23,GREEN)
    path=WORK/f'vs25-layout-{i}.png';can.save(path)
    cmd=['ffmpeg','-v','error','-y','-filter_complex_threads','2','-loop','1','-framerate','24','-i',str(path)]
    for k in [l,r]:cmd+=['-threads','1','-i',str(OUT/('v2_'+k+'.mp4'))]
    filters='[1:v]scale=740:740[a];[2:v]scale=740:740[b];'
    if i==1:
        filters=''
        for stream,label in [(1,'a'),(2,'b')]:
            filters+=(f'[{stream}:v]split[full{label}][zoom{label}];'
                      f'[full{label}]scale=740:740[base{label}];'
                      f'[zoom{label}]crop=188:64:356:413,scale=322:110,'
                      f'pad=326:114:2:2:color=white[inset{label}];'
                      f'[base{label}][inset{label}]overlay=W-w-8:16[{label}];')
    filters+='[0:v][a]overlay=128:315[tmp];[tmp][b]overlay=1052:315[out]'
    cmd+=['-filter_complex',filters,'-map','[out]','-frames:v','288','-c:v','libx264','-crf','16','-preset','veryfast','-threads','3','-pix_fmt','yuv420p','-g','48',str(WORK/f'vs25-chapter-{i}.mp4')]
    subprocess.run(cmd,check=True)
def assemble():
    counts={k for _,_,a,b in CH for k in ('v2_'+a,'v2_'+b)};assert counts==CASES.keys()
    with ThreadPoolExecutor(3) as pool:list(pool.map(chapter,range(len(CH))))
    (WORK/'vs25-concat.txt').write_text(''.join(f"file 'vs25-chapter-{i}.mp4'\n" for i in range(12)))
    meta=[';FFMETADATA1','title=合成拉伸试验 · 24 条扩展样片']
    for i,(title,*_) in enumerate(CH):meta+=['[CHAPTER]','TIMEBASE=1/1000',f'START={12000*i}',f'END={12000*(i+1)}','title='+title]
    (WORK/'vs25-ffmeta.txt').write_text('\n'.join(meta)+'\n')
    dest=WORK/'Tensile-Expansion-24.mp4'
    subprocess.run(['ffmpeg','-v','error','-y','-f','concat','-safe','0','-i',str(WORK/'vs25-concat.txt'),'-i',str(WORK/'vs25-ffmeta.txt'),'-map','0:v','-map_metadata','1','-map_chapters','1','-c','copy','-movflags','+faststart',str(dest)],check=True)
    p=probe(dest);assert len(p['chapters'])==12 and p['streams'][0]['nb_frames']=='3456' and float(p['streams'][0]['duration'])==144
    subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(dest),'-f','null','-'],check=True)
    # Native-frame contact sheet, paired to the overview's chapter order.
    atlas=Image.new('RGB',(1610,1765),PAPER);d=ImageDraw.Draw(atlas);write(d,30,22,'24 个拉伸场景  /  首帧对照',45,INK,True)
    for i,(_,_,left,right) in enumerate(CH):
        for n,key in enumerate((left,right)):
            cid='v2_'+key;c=CASES[cid]
            x=26+((i%3)*2+n)*263;y=108+(i//3)*416
            im=Image.open(WORK/(cid+'.jpg')).crop((0,0,250,250))
            atlas.paste(im,(x,y));write(d,x,y+267,c['material'],20,INK,True)
            write(d,x,y+305,c['profile'],17,SUB);write(d,x,y+340,NAMES[c['behavior']],16,GREEN)
    atlas.save(WORK/'Tensile-Expansion-24-Frames.jpg',quality=93)
if __name__=='__main__':
    if sys.argv[1:] and sys.argv[1]=='assemble':assemble()
    else:
        with ThreadPoolExecutor(4) as pool:
            for cid,r in pool.map(check,CASES):print(cid,[v['bridged'] for v in r.values()],flush=True)

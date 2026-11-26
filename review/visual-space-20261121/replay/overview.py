"""Four three-way chapters and a V1 comparison from the actual encoded videos."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import csv, subprocess, io
from PIL import Image, ImageDraw, ImageFont, ImageOps
from model import CASES, HERE, HARDWARE, FPS
from finish import image_at
WORK=HERE.parent;ROOT=WORK.parents[1];CLIPS=WORK/'clips';OUT=WORK/'overview';OUT.mkdir(exist_ok=True)
PAPER='#F5F2E9';INK='#202F34';MUTED='#56615F';ACCENT='#007365'
SANS='/System/Library/Fonts/STHeiti Light.ttc';BOLD='/System/Library/Fonts/STHeiti Medium.ttc'
def font(size,bold=False):return ImageFont.truetype(BOLD if bold else SANS,size)
def label(d,xy,s,size,col=INK,bold=False):d.text(xy,s,font=font(size,bold),fill=col,anchor='lt')
def image_sec(p,seconds):
    data=subprocess.check_output(['ffmpeg','-v','error','-ss',str(seconds),'-i',str(p),'-frames:v','1','-f','image2pipe','-c:v','png','-'])
    return Image.open(io.BytesIO(data)).convert('RGB')
CS=list(CASES.values())
TITLES=['金属','高分子','复合材料','陶瓷']
CONTEXT=['观察加载时的截面收缩，以及断后保留的颈部。','观察自由段伸长、断开与回缩，两端夹持段随夹具运动。','观察编织表面、轴向纤维纹理和端部贴片，再看试样失去贯通。','观察圆棒、厚扁条和方杆在小变形后的快速断开。']
SHORT=['退火态铜','铝合金薄板','退火态黄铜带','着色硅橡胶','热塑性聚氨酯','乙丙橡胶片','碳纤维／环氧编织板','玻纤／树脂拉挤棒','芳纶／环氧单向层板','致密氧化铝','氮化硅','着色氧化锆']
def chapter(i):
    can=Image.new('RGB',(1920,1080),PAPER);d=ImageDraw.Draw(can)
    label(d,(54,37),'合成拉伸试验   /   试样与装夹',24,ACCENT,True)
    label(d,(52,83),TITLES[i],66,INK,True)
    label(d,(476,117),CONTEXT[i],28,MUTED)
    d.line((54,176,1866,176),fill='#B0BBB6',width=2)
    xs=[54,666,1278]
    for k,c in enumerate(CS[i*3:i*3+3]):
        x=xs[k];label(d,(x,210),SHORT[3*i+k],38,INK,True)
        label(d,(x,261),c['profile'],26,MUTED)
        d.rectangle((x,318,x+587,905),fill='#DCE0DB')
        d.rectangle((x,945,x+9,978),fill='#'+c['color'])
        label(d,(x+23,945),HARDWARE[c['jaw']],31,INK,True)
        label(d,(x,1006),('水平' if c['axis']=='horizontal' else '竖直')+'画面轴向   ·   '+str(c['t'])+' 秒断开',23,MUTED)
    still=OUT/f'layout-{i}.png';can.save(still)
    cmd=['ffmpeg','-v','error','-y','-filter_complex_threads','3','-loop','1','-framerate','24','-i',str(still)]
    filters=['[0:v]format=yuv420p[b0]']
    for k,c in enumerate(CS[i*3:i*3+3]):
        cmd+=['-i',str(CLIPS/(c['id']+'.mp4'))]
        filters +=[f'[{k+1}:v]scale=588:588:flags=lanczos[t{k}]',f'[b{k}][t{k}]overlay={xs[k]}:318[b{k+1}]']
    cmd+=['-filter_complex',';'.join(filters),'-map','[b3]','-frames:v','288','-c:v','libx264','-crf','15','-preset','veryfast','-threads','3','-pix_fmt','yuv420p','-g','48',str(OUT/f'chapter-{i}.mp4')]
    subprocess.run(cmd,check=True)
def intro():
    can=Image.new('RGB',(1920,1080),PAPER);d=ImageDraw.Draw(can)
    label(d,(55,44),'拉伸试验   /   新旧场景对照',27,ACCENT,True)
    label(d,(51,108),'从同一根圆棒，到不同的试样与夹具',68,INK,True)
    label(d,(54,211),'同为金属圆棒，先看三批样片的原始画面。随后按材料并排播放 12 条新片。',32,MUTED)
    names=['已发布 V1','上一批参数对照','本批独立合成']
    subs=['银灰色圆棒，竖直装夹','沿用圆棒模板，改变颈缩程度','铜色缩径圆棒，水平开槽筒夹']
    paths=[ROOT/'datasets/video-V1/videos/metal_round_ductile_baseline_v1.mp4',ROOT/'review/parameter-coverage-20261120/m1_a3.mp4',CLIPS/'m_copper.mp4']
    for k,(name,sub,p) in enumerate(zip(names,subs,paths)):
        x=54+k*612;label(d,(x,318),name,39,INK,True)
        pic=image_sec(p,0);tile=Image.new('RGB',(588,438),'#242E32');pic.thumbnail(tile.size,Image.Resampling.LANCZOS)
        tile.paste(pic,((588-pic.width)//2,(438-pic.height)//2));can.paste(tile,(x,386))
        label(d,(x,857),sub,27,MUTED)
    d.line((54,967,1865,967),fill='#AAB8B0',width=2)
    label(d,(54,995),'来源核验   /   上批 57 条中，18 条直接重采样 V1，30 条沿用 V1 模板重绘。',25,ACCENT)
    can.save(OUT/'opening.png')
    subprocess.run(['ffmpeg','-v','error','-y','-loop','1','-framerate','24','-i',str(OUT/'opening.png'),'-frames:v','120','-c:v','libx264','-crf','15','-preset','veryfast','-pix_fmt','yuv420p','-g','48',str(OUT/'intro.mp4')],check=True)
def join():
    chapters=[('新旧场景对照',5,'intro.mp4')]+[(v,12,f'chapter-{i}.mp4') for i,v in enumerate(TITLES)]
    (OUT/'list.txt').write_text(''.join("file '"+p+"'\n" for _,_,p in chapters))
    meta=[';FFMETADATA1','title=拉伸试样与夹具 · 独立合成样片'];t=0
    for title,d,p in chapters:
        meta+=['[CHAPTER]','TIMEBASE=1/1000',f'START={1000*t}',f'END={1000*(t+d)}','title='+title];t+=d
    (OUT/'chapters.txt').write_text('\n'.join(meta)+'\n')
    subprocess.run(['ffmpeg','-v','error','-y','-f','concat','-safe','0','-i',str(OUT/'list.txt'),'-i',str(OUT/'chapters.txt'),'-map','0:v','-map_metadata','1','-map_chapters','1','-c','copy','-movflags','+faststart',str(OUT/'Tensile-Visual-Space.mp4')],check=True)
def sheet():
    sheet=Image.new('RGB',(1256,1992),PAPER);d=ImageDraw.Draw(sheet)
    label(d,(36,22),'拉伸试样与夹具',40,INK,True);label(d,(780,36),'12 个独立场景  /  成片首帧',24,ACCENT)
    for i,c in enumerate(CS):
        x=32+(i%3)*404;y=87+(i//3)*475
        pic=image_at(CLIPS/(c['id']+'.mp4'),0).resize((385,385),Image.Resampling.LANCZOS)
        # Keep the entire square image including the two grips.
        sheet.paste(pic,(x,y))
        label(d,(x,y+398),SHORT[i],26,INK,True);label(d,(x,y+435),c['profile']+' · '+HARDWARE[c['jaw']],19,MUTED)
    sheet.save(OUT/'Visual-Space-Contact-Sheet.jpg',quality=93)
def comparison():
    old=['metal_round_ductile_baseline_v1','polymer_black_dogbone_baseline_v2','composite_interface_debond_simultaneous_baseline_v0_4','ceramic_dogbone_brittle_baseline_v1']
    prior=['m1_a3','p1_a100_t15','c2_base','k1_mid']
    can=Image.new('RGB',(2060,1588),PAPER);d=ImageDraw.Draw(can)
    label(d,(36,24),'试样与装夹的外观对照',44,INK,True)
    label(d,(36,95),'从各成片提取首帧。每行左两格为历史样例，右三格为本批独立合成。',26,MUTED)
    for k,h in enumerate(['V1 样例','上一批样例','本批样片 A','本批样片 B','本批样片 C']):
        label(d,(112+k*389,168),h,29,ACCENT,k>=2)
    for i in range(4):
        y=230+333*i
        label(d,(28,y+113),TITLES[i] if i!=2 else '复材',23,INK,True)
        trip=CS[i*3:i*3+3]
        paths=[ROOT/'datasets/video-V1/videos'/(old[i]+'.mp4'),ROOT/'review/parameter-coverage-20261120'/(prior[i]+'.mp4')]+[CLIPS/(c['id']+'.mp4') for c in trip]
        for k,path in enumerate(paths):
            pic=image_sec(path,0);pic.thumbnail((365,256),Image.Resampling.LANCZOS)
            x=110+k*389;tile=Image.new('RGB',(365,256),'#29363B')
            tile.paste(pic,((365-pic.width)//2,(256-pic.height)//2));can.paste(tile,(x,y))
            caption=([['圆棒颈缩','黑色狗骨','层间脱粘试样','狗骨试样'][i],['颈缩程度变体','伸长变体','界面开口基准','裂区位置基准'][i]]+SHORT[3*i:3*i+3])[k]
            label(d,(x,y+270),caption,22,INK)
    can.save(OUT/'V1-to-New-Scenes.jpg',quality=94)
if __name__=='__main__':
    intro()
    with ThreadPoolExecutor(2) as pool:list(pool.map(chapter,range(4)))
    join();sheet();comparison()

"""Assign reproducible 24-fps durations to a directory of original 12-second review clips."""
import argparse
import bisect
import hashlib
import json
import random
import secrets
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

FPS=24
ORIGINAL_FRAMES=288
def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()
def draw_counts(size,rng):
    # A frame is the unit of sampling. Draw without replacement within a batch.
    candidates=list(range(8*FPS,16*FPS+1))
    return rng.sample(candidates,size)
def mapping(record,count,rng):
    event=round(record['configuration']['t']*FPS)
    start=event-6
    stop=max(event+14,record['geometry_and_event_checks']['post_motion_stops_frame']+5)
    # Keep the entire damage / slip / rebound interval at native speed.
    # Vary the duration of loading as well as the terminal viewing window.
    tail=min(3*FPS,max(30,round(.17*count)+rng.randint(-8,8)))
    pre=count-tail-(stop-start+1)
    assert 1<pre and stop<287
    before=[round(i*start/pre) for i in range(pre)]
    before=[min(x,start-1) for x in before]
    after=[stop+max(1,round((i+1)*(287-stop)/tail)) for i in range(tail)]
    sequence=before+list(range(start,stop+1))+after
    assert len(sequence)==count and sequence[0]==0 and sequence[-1]==287
    assert all(a<=b for a,b in zip(sequence,sequence[1:]))
    return sequence,start,stop
def run_raw(src,dst,sequence):
    # Decode one source frame at a time. Pixel format and the native event sequence stay intact.
    decode=['ffmpeg','-v','error','-xerror','-threads','1','-i',str(src),'-map','0:v:0','-pix_fmt','yuv420p','-f','rawvideo','-threads','1','-']
    encode=['ffmpeg','-v','error','-y','-f','rawvideo','-pix_fmt','yuv420p','-s','900x900','-r','24','-i','-','-c:v','libx264','-threads','2','-qp','1','-preset','veryfast','-movflags','+faststart',str(dst)]
    freq=[0]*ORIGINAL_FRAMES
    for f in sequence:freq[f]+=1
    # Key-state similarity is checked against the actual input Y plane after decoding the output.
    with subprocess.Popen(decode,stdout=subprocess.PIPE) as reader,subprocess.Popen(encode,stdin=subprocess.PIPE) as writer:
        for n in freq:
            data=reader.stdout.read(900*900*3//2)
            assert len(data)==900*900*3//2
            for _ in range(n):writer.stdin.write(data)
        assert reader.stdout.read(1)==b''
        writer.stdin.close()
        assert writer.wait()==0 and reader.wait()==0
def decoded_frames(path,frames,rgb=False):
    import numpy as np
    selected=sorted(set(frames))
    filt='select='+ '+'.join(f'eq(n\\,{f})' for f in selected)+(',format=rgb24' if rgb else ',extractplanes=y')
    cmd=['ffmpeg','-v','error','-xerror','-threads','1','-i',str(path),'-vf',filt,'-fps_mode','passthrough','-f','rawvideo','-threads','1','-']
    buf=subprocess.check_output(cmd)
    arr=np.frombuffer(buf,np.uint8).reshape((-1,900,900,3) if rgb else (-1,900,900))
    assert len(arr)==len(selected)
    return dict(zip(selected,arr))
def check_seam_windows(record,path):
    import numpy as np
    from finish import joins_edges
    windows=record['encoded']['pixels_around_seam']
    frames=decoded_frames(path,[int(f) for f in windows],rgb=True)
    checks=record['geometry_and_event_checks']
    for key,r in windows.items():
        x,y,X,Y=r['window'];tile=frames[int(key)][y:Y,x:X].astype(float)
        if record['configuration']['axis']=='horizontal':tile=tile.transpose(1,0,2)
        left=np.median(tile[:,:4],1)[:,None,:];right=np.median(tile[:,-4:],1)[:,None,:]
        bg=left+(right-left)*np.linspace(0,1,tile.shape[1])[None,:,None]
        mask=np.max(abs(tile-bg),2)>12
        r['bridged']=bool(joins_edges(mask))
        r['material_on_both_window_edges']=bool(mask[0].sum()>3 and mask[-1].sum()>3)
    loss=checks['loss_of_connection_frame']
    if loss is not None and record['id']!='v2_film_root':
        checks['first_visible_full_separation_frame']=min(int(f) for f,r in windows.items()
            if int(f)>=loss and not r['bridged'] and r['material_on_both_window_edges'])

def update_one(job):
    import numpy as np
    srcdir,outdir,cid,n,subseed,seed=job
    src=srcdir/(cid+'.mp4');out=outdir/src.name
    j=json.loads(src.with_suffix('.json').read_text());enc=j['encoded']
    assert (enc['frames'],enc['fps'],enc['width'],enc['height'],enc['sha256'])==(288,24,900,900,digest(src))
    seq,start,stop=mapping(j,n,random.Random(subseed))
    def at(f):
        if f is None:return None
        i=bisect.bisect_left(seq,f)
        assert seq[i]==f,(cid,f)
        return n-1 if f==287 else i
    run_raw(src,out,seq)
    stream=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(out)]))['streams'][0]
    assert (stream['codec_name'],stream['width'],stream['height'],stream['pix_fmt'],stream['r_frame_rate'],int(stream['nb_frames']))==('h264',900,900,'yuv420p','24/1',n)
    assert abs(float(stream['duration'])-n/FPS)<.00001
    g=j['geometry_and_event_checks']; event=j['configuration']['t']*FPS
    keys=[k for k in g if k.endswith('_frame')]
    evidence={0,round(event)-1,round(event),287,g['post_motion_stops_frame']}
    evidence.update(g[k] for k in keys if g[k] is not None)
    evidence.update(int(f) for f in enc.get('pixels_around_seam',{}))
    evidence.update(m['frame'] for m in g.get('encoded_pixel_checks',[]))
    evidence.update(int(f) for f in g.get('measurements',{}))
    outframes=[at(f) for f in evidence];a=decoded_frames(src,evidence);b=decoded_frames(out,outframes)
    maxdiff=0;maxmean=0.
    for f in evidence:
        difference=np.abs(a[f].astype('int16')-b[at(f)])
        maxdiff=max(maxdiff,int(difference.max()));maxmean=max(maxmean,float(difference.mean()))
    assert maxmean<.20 and maxdiff<=12,(cid,maxmean,maxdiff)
    old_encoded_hash=enc['sha256']
    for k in keys:g[k]=at(g[k])
    if 'measurements' in g:g['measurements']={str(at(int(f))):v for f,v in g['measurements'].items()}
    for line in g.get('encoded_pixel_checks',[]):line['frame']=at(line['frame'])
    if 'pixels_around_seam' in enc:enc['pixels_around_seam']={str(at(int(f))):v for f,v in enc['pixels_around_seam'].items()}
    if 'pixels_around_seam' in enc:check_seam_windows(j,out)
    if cid=='v2_film_root':
        g['visible_evidence']=f'下夹口局部目检，第 {at(167)} 帧薄膜连续至唇缘，第 {at(168)} 帧出现背景间隙。'
    original_t=j['configuration']['t']
    j['configuration']['t']=at(round(event))/FPS
    if 'authored_break_time_s' in j['generation']:j['generation']['authored_break_time_s']=j['configuration']['t']
    enc.update(frames=n,seconds=n/FPS,sha256=digest(out),full_decode=True)
    if 'ffprobe_stream' in enc:enc['ffprobe_stream']={k:stream[k] for k in enc['ffprobe_stream']}
    j['timing']=dict(batch_seed=seed,clip_seed=subseed,range_seconds=[8,16],source_seconds=12,source_fps=24,source_event_time_s=original_t,
       source_video_sha256=old_encoded_hash,source_record_sha256=digest(src.with_suffix('.json')),
       replay_script_sha256=digest(Path(__file__)),output_frame_to_source_frame=seq,
       protected_source_frames=[start,stop],protected_output_frames=[at(start),at(stop)],
       verified_keyframes=len(evidence),max_keyframe_luma_error=maxdiff,max_mean_keyframe_luma_error=round(maxmean,5),
       description='在 8 至 16 秒区间按帧数无放回抽样；再独立分配加载与末态时长，连续保留事件前后原始帧。数组下标为成片帧号，值为 12 秒源片帧号，均从 0 起。')
    out.with_suffix('.json').write_text(json.dumps(j,ensure_ascii=False,indent=2)+'\n')
    return cid,n
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('input',type=Path);p.add_argument('output',type=Path);p.add_argument('--seed',type=int);args=p.parse_args()
    if args.input.resolve()==args.output.resolve():p.error('Use a separate staging directory.')
    ids=sorted(f.stem for f in args.input.glob('*.mp4'));assert ids
    seed=secrets.randbits(63) if args.seed is None else args.seed
    rng=random.Random(seed);counts=draw_counts(len(ids),rng)
    print('seed',seed,flush=True)
    jobs=[(args.input,args.output,k,n,rng.getrandbits(63),seed) for k,n in zip(ids,counts)]
    with ThreadPoolExecutor(4) as pool:
        for cid,n in pool.map(update_one,jobs):print(cid,n,flush=True)
if __name__=='__main__':main()

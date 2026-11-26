"""Independent geometry extensions to the 2026-11-21 mesh generator."""
import numpy as np
import model as m
from model import GRIP,END,Surface,unit,smooth,grid_faces,ring_part,sleeve,block,screw,rgb

def build_grip(c,sign):
    kind=c['jaw']
    if kind not in ('seat','socket','wide','mandrel'):
        return m.hardware(c,sign)
    if kind=='mandrel':
        shell=m.hardware(dict(c,jaw='collet'),sign)
        s=Surface();inner=c['end']/2-c['wall']
        sleeve(s,inner,1.48,2.32,'A0ADB6',lip=.018)
        sleeve(s,inner+.06,2.19,2.32,'677783')
        v,t,col,g=s.finish();v[:,2]*=sign
        return (np.vstack((shell[0],v)),np.vstack((shell[1],t+len(shell[0]))),np.vstack((shell[2],col)),np.r_[shell[3],g])
    s=Surface();body=m.PAINT[c['frame']]
    if kind=='wide':
        half=(c['depth']+(.13 if c.get('tabs') else 0))/2
        w=c['end']+.60
        for side in [-1,1]:
            a,b=sorted([side*half,side*(half+.115)])
            block(s,0,1.94,w,.52,a,b,'4A5557',.035)
            a,b=sorted([side*(half+.115),side*(half+.30)])
            block(s,0,2.04,w+.25,.69,a,b,body,.10)
        for x in [-w/2+.08,w/2-.08]:
            screw(s,x,-half-.34,2.08,.103)
            sleeve(s,.075,-half-.32,half+.32,'76828A',pos=(x,0,2.08),axis='y',steps=20)
        block(s,0,2.48,w*.84,.4,-.30,.34,body)
    elif kind=='socket':
        r=c['end']/2+.16
        sleeve(s,r,GRIP,2.38,'BBB6A1',inside=c['end']/2 if c['section']=='round' else 0,lip=.02)
        # Potting compound embeds the yarns at each end.
        if c['section']=='tow':
            sleeve(s,r-.018,GRIP-.028,GRIP+.06,'9D8064',lip=.008)
        sleeve(s,r+.09,1.93,2.48,'586D76',inside=r-.02,steps=12)
        sleeve(s,r+.11,2.28,2.38,body,inside=r-.02)
        sleeve(s,r*.75,2.36,2.70,'83919A')
    else:
        # A load seat underneath the outward-facing enlarged head. Lip ID clears the stem.
        a=c['end']/2;stem=c['width']/2
        for j in range(2):
            ring_part(s,[(stem+.018,1.68),(a+.18,1.68),(a+.22,1.81),(a+.22,2.26),(a+.024,2.26),(a+.024,1.79),(stem+.018,1.79)],'A8ABA9',.43,j*np.pi+.015,(j+1)*np.pi-.015,32)
        sleeve(s,a+.30,1.98,2.37,body,inside=a+.022,steps=24)
        sleeve(s,a+.16,2.31,2.62,'61727A',inside=a*.54)
        sleeve(s,a*.75,2.49,2.72,'82919B')
    sleeve(s,.25,2.60,3.00,'8898A0');sleeve(s,.32,2.76,2.89,'495B67')
    sleeve(s,.19,2.94,5.8,'BDCBD1')
    v,t,col,g=s.finish();v[:,2]*=sign
    return v,t,col,g

def specimen(c):
    kind=c['section']
    if kind not in ('button','tube','tow','rib') and not c.get('edge_cut'):
        return m.specimen(c)
    if c.get('edge_cut') or kind=='rib':
        v,t,col,g,side=m.specimen(dict(c,section='flat'))
        if c.get('edge_cut'):
            v[:,0]*=1-c['edge_cut']*np.exp(-((v[:,2]-c['z'])/.40)**2)
        else:
            # Material ridges smoothly flatten as they enter the opposed jaws.
            rib=(.5+.5*np.cos(v[:,0]/c['width']*6*np.pi))**4
            v[:,1]*=1+.76*rib*(1-smooth((abs(v[:,2])-1.16)/.44))
        return v,t,col,g,side
    surface=Surface();flags=[]
    def add(v,t,color,gloss,side):
        surface.add(v,t,color,gloss);flags.extend([side]*np.asarray(v).reshape(-1,3).shape[0])
    angles=np.linspace(0,np.pi*2,41)
    ca,sa=np.cos(angles),np.sin(angles)
    for side in [-1,1]:
        stations=np.linspace(-END,c['z'],52) if side<0 else np.linspace(c['z'],END,52)
        # Exact, coincident bearing planes seat the two button heads.
        if kind=='button':
            stations=np.sort(np.unique(np.r_[stations,side*np.array([1.79,1.791,1.85])]))
        strands=range(7) if kind=='tow' else range(1)
        for strand in strands:
            offset=(strand-3)*.10 if kind=='tow' else 0.
            r=np.full_like(stations,c['width']/2)
            if kind=='tow':r[:]=.0435
            if kind=='button':r=c['width']/2+(c['end']-c['width'])/2*np.clip((abs(stations)-1.79)/.001,0,1)
            depths=.74 if kind=='tow' else 1.
            radii=[r,r-c['wall']] if kind=='tube' else [r]
            hue=rgb(c['color'])*(1+(strand%3-1)*.075 if kind=='tow' else 1)
            for ix,rad in enumerate(radii):
                x=offset+rad[:,None]*ca;y=rad[:,None]*sa*depths
                verts=np.stack((x,y,np.broadcast_to(stations[:,None],x.shape)),2)
                add(verts,grid_faces(*x.shape),hue*(.57 if ix else 1),.53 if kind!='tow' else .21,side)
            for j in [0,-1]:
                outer=np.column_stack((offset+r[j]*ca,r[j]*sa*depths,np.full(len(ca),stations[j])))
                if kind=='tube':
                    ir=r[j]-c['wall'];inner=np.column_stack((offset+ir*ca,ir*sa,np.full(len(ca),stations[j])))
                    add(np.vstack((outer,inner)),grid_faces(2,len(ca)),hue*.86,.32,side)
                else:
                    add(np.vstack(([offset,0,stations[j]],outer)),[(0,k+1,k+2) for k in range(len(ca)-1)],hue*.8,.23,side)
    return (*surface.finish(),np.array(flags))

def position(c,v,side,f):
    mode=c['behavior'];e=c['t']*m.FPS;z=v[:,2];x=v[:,0];center=c['z']
    t=smooth((f-6)/(e-7))
    grid=np.linspace(-END,END,601); free=1-smooth((abs(grid)-1.15)/.47)
    if mode in ('neck','neck_hold'):
        strain=(.075*t+1.06*smooth((t-.22)/.78)*np.exp(-.5*((grid-center)/.25)**2))*free
    else:
        amp=c.get('amplitude',.012 if c['family']=='陶瓷' else .024)
        strain=t*amp*free
    integral=np.r_[0,np.cumsum((strain[1:]+strain[:-1])*.5*np.diff(grid))]
    lift=float(integral[-1]);q=v.copy()
    q[:,:2]/=np.sqrt(1+np.interp(z,grid,strain))[:,None]
    q[:,2]+=np.interp(z,grid,integral)
    relief=.008*np.sin(x*8) if mode in ('root','slip') else .015*np.sin(x*11)+.036*x
    q[:,2]+=relief*(1-smooth(abs(z-center)/.27))
    if f<e or mode in ('neck_hold','load_hold'):return q,lift
    side_distance=np.where(side<0,max(center+GRIP,.001),max(GRIP-center,.001))
    u=np.clip(abs(z-center)/side_distance,0,1)
    weight=1-smooth(u)
    if mode=='slip':
        # Upper jaw pulls away from the intact loading path; both original seam rims stay coincident.
        t=smooth((f-e)/30);recover=.55*t
        q[:,2]-=recover*np.interp(z,grid,integral)
        q[:,:2]=v[:,:2]/np.sqrt(1+(1-recover)*np.interp(z,grid,strain))[:,None]
        return q,lift+.82*t
    # Axial elastic recovery is bounded by the extension stored in each side.
    # Additional separation after total unloading comes from visible crosshead travel.
    local_extension=np.interp(z,grid,integral)
    recoil=np.where(side<0,-local_extension,lift-local_extension)
    if mode=='partial' or c['id']=='v2_alumina_through':
        prog=smooth((f-e+1)/18)
        edge=smooth((abs(x)/(c['width']/2)-.24)/.76)
        released=.95*prog*edge
        travel=0.
        if mode=='snap' and f>=e+20:
            released=.95
            travel=.18*smooth((f-e-19)/8)
        q[:,2]+=released*recoil+(side>0)*travel
        return q,lift+travel
    if mode=='tow':
        strand=np.clip(np.rint(x/.10+3),0,6).astype(int)
        onset=e+np.array([0,4,2,9,6,12,8])[strand]
        released=np.where(f>=onset,.42+.52*smooth((f-onset)/4),0.)
        travel=.19*smooth((f-e-11)/10)
        q[:,2]+=released*recoil+(side>0)*travel
        return q,lift+travel
    elif mode=='snap':
        travel=.17*smooth((f-e+1)/8)
        q[:,2]+=.92*recoil+(side>0)*travel
        return q,lift+travel
    elif mode=='root':
        recovery=.23+.65*smooth((f-e)/14)
        upper=side>0
        q[upper,2]+=recovery*(lift-local_extension[upper])
        q[upper,:2]=v[upper,:2]/np.sqrt(1+(1-recovery)*np.interp(z[upper],grid,strain))[:,None]
    else:
        gape=.16 if mode=='neck' else .13
        if mode=='elastic':
            gape+=max(.76*lift-.13,0)*smooth((f-e)/14)
            relaxed=1+np.interp(z,grid,strain)-gape*.5*6*u*(1-u)/side_distance
            q[:,:2]=v[:,:2]/np.sqrt(relaxed[:,None])
        q[:,2]+=side*gape/2*weight
    return q,lift

def last_motion(c):
    e=c['t']*m.FPS
    if c['id']=='v2_alumina_through':return e+27
    return e+{'partial':18,'elastic':14,'root':14,'slip':30,'tow':21,'snap':7}.get(c['behavior'],0)

"""Geometry and material-coordinate loading for discrete synthetic tensile scenes."""
from pathlib import Path
import json
import numpy as np

HERE = Path(__file__).resolve().parent
CASES = {c['id']:c for c in json.loads((HERE/'cases.json').read_text())}
FPS, FRAMES = 24, 288
GRIP, END = 1.68, 2.17
HARDWARE = {'collet':'开槽筒夹','plate':'螺栓压板夹具','wedge':'双楔夹具','air':'气动平口夹具'}
PAINT = {'green':'567E76','cream':'AC9A82','slate':'53677D'}
def rgb(h):
    return np.array([int(h[i:i+2],16) for i in (0,2,4)],float)
def smooth(x):
    x=np.clip(x,0,1)
    return x*x*(3-2*x)
def unit(v):
    return v/np.maximum(np.linalg.norm(v,axis=-1,keepdims=True),1e-12)

class Surface:
    def __init__(self):
        self.vertices=[]; self.faces=[]; self.colors=[]; self.gloss=[]
    def add(self,v,t,col,gloss=.25):
        v=np.asarray(v,float).reshape(-1,3)
        self.faces.append(np.asarray(t,dtype=np.int32)+sum(len(p) for p in self.vertices))
        self.vertices.append(v)
        self.colors.append(np.broadcast_to(rgb(col) if isinstance(col,str) else col,v.shape).copy())
        self.gloss.append(np.full(len(v),gloss))
    def finish(self):
        return tuple(np.ascontiguousarray(np.concatenate(s)) for s in (self.vertices,self.faces,self.colors,self.gloss))

def grid_faces(rows,cols):
    i=np.arange((rows-1)*cols).reshape(-1,cols)[:,:-1].ravel()
    return np.vstack((np.stack((i,i+1,i+cols+1),1),np.stack((i,i+cols+1,i+cols),1)))

def ring_part(s, profile, col, gloss=.35, start=0., stop=2*np.pi, steps=48, axis='z', pos=(0,0,0)):
    """Revolve a closed cross section; sectors retain an inner cylindrical gripping face."""
    a=np.linspace(start,stop,steps+1)
    def points(rad,z):
        v=np.column_stack((rad*np.cos(a),rad*np.sin(a),np.full(len(a),z)))
        if axis=='y':v=v[:,[0,2,1]]
        if axis=='x':v=v[:,[2,1,0]]
        return v+pos
    rings=[points(r,z) for r,z in profile]
    for v,w in zip(rings,rings[1:]+rings[:1]):
        s.add(np.vstack((v,w)),grid_faces(2,len(a)),col,gloss)
    if stop-start<6.28:
        for k in [0,-1]:
            s.add([r[k] for r in rings],[(0,i,i+1) for i in range(1,len(rings)-1)],col,gloss)
def sleeve(s,r,z0,z1,col,inside=0,lip=.03,**kw):
    b=min(lip,abs(z1-z0)/3,(r-inside)/3); a,bz=sorted([z0,z1])
    ring_part(s,[(inside,a),(r-b,a),(r,a+b),(r,bz-b),(r-b,bz),(inside,bz)],col,**kw)
def prism(s,outline,y0,y1,col,gloss=.23):
    sides=[np.array([(x,y,z) for x,z in outline]) for y in (y0,y1)]
    for side in sides:s.add(side,[(0,i,i+1) for i in range(1,len(side)-1)],col,gloss)
    for i in range(len(outline)):
        j=(i+1)%len(outline);s.add([sides[0][i],sides[0][j],sides[1][j],sides[1][i]],[(0,1,2),(0,2,3)],col,gloss)
def block(s,x,z,w,h,y0,y1,col,b=.06):
    a=w/2;c=h/2;b=min(b,a/2,c/2)
    outline=[(-a+b,-c),(a-b,-c),(a,-c+b),(a,c-b),(a-b,c),(-a+b,c),(-a,c-b),(-a,-c+b)]
    prism(s,[(x+i,z+j) for i,j in outline],y0,y1,col)
def screw(s,x,y,z,r):
    sleeve(s,r,-.038,.038,'A4AFB5',pos=(x,y,z),axis='y',steps=20)
    sleeve(s,r*.49,-.047,-.036,'273842',pos=(x,y,z),axis='y',steps=6,lip=.002)
def end_depth(c):
    return c['depth']+(.13 if c.get('tabs') else 0.)
def hardware(c,sign):
    s=Surface(); body=PAINT[c['frame']]; dark='43505B'; steel='AEBAC0'
    finish=2.80
    if c['jaw']=='collet':
        rad=c['end']/2
        for j in range(6):
            a=j*np.pi/3
            ring_part(s,[(rad,GRIP),(rad+.09,GRIP),(rad+.22,1.87),(rad+.22,2.20),(rad,2.20)],'A8B4BC',.64,a+.033,a+np.pi/3-.033,9)
        sleeve(s,rad+.32,1.90,2.25,dark,rad+.215)
        sleeve(s,rad+.43,2.20,2.67,steel,rad+.082,steps=12)
        for z in [2.32,2.47]:sleeve(s,rad+.448,z,z+.055,'657582',rad+.39,steps=48,lip=.008)
        sleeve(s,rad+.27,2.62,finish,body)
    else:
        half=end_depth(c)/2; width=c['end']+.42; edge=width/2
        if c['jaw']=='wedge':
            for side in [-1,1]:
                # A slope on the outer face of each opposed jaw seats in its housing.
                yz=[(half,GRIP),(half+.16,GRIP),(half+.36,2.34),(half,2.34)]
                verts=[np.array([(x,side*y,z) for y,z in yz]) for x in [-edge,edge]]
                for v in verts:s.add(v,[(0,1,2),(0,2,3)],steel,.42)
                for i in range(4):
                    j=(i+1)%4;s.add([verts[0][i],verts[0][j],verts[1][j],verts[1][i]],[(0,1,2),(0,2,3)],steel,.45)
            prism(s,[(-edge-.19,2.03),(edge+.19,2.03),(edge+.33,2.53),(edge+.25,2.72),(-edge-.25,2.72),(-edge-.33,2.53)],-.60,-.48,body)
            for x in [-edge-.10,edge+.10]:block(s,x,2.37,.19,.67,-.56,.52,dark)
            block(s,0,2.57,width+.32,.32,-.47,.54,body)
            for x in [-edge*.85,edge*.85]:screw(s,x,-.62,2.45,.075)
        elif c['jaw']=='plate':
            for side in [-1,1]:
                a,b=sorted([side*half,side*(half+.22)])
                block(s,0,1.98,width+.25,.60,a,b,steel,.10)
            for x in [-(c['end']/2+.13),c['end']/2+.13]:
                for z in [1.83,2.12]:
                    sleeve(s,.07,-half-.22,half+.22,dark,pos=(x,0,z),axis='y',steps=16)
                    screw(s,x,-half-.245,z,.105)
            block(s,0,2.40,width+.25,.38,-.35,.45,body)
            block(s,0,2.65,width*.65,.30,-.30,.36,dark)
        else:
            for side in [-1,1]:
                a,b=sorted([side*half,side*(half+.14)])
                block(s,0,1.95,width,.54,a,b,steel)
            for x in [-edge-.075,edge+.075]:block(s,x,2.20,.16,.89,-.40,.56,dark)
            block(s,0,2.50,width+.32,.37,-.42,.60,body)
            sleeve(s,.33,-.64,-half-.14,body,pos=(0,0,1.99),axis='y')
            sleeve(s,.25,-.72,-.63,'81959F',pos=(0,0,1.99),axis='y')
            screw(s,0,-.73,1.99,.09)
            block(s,0,2.10,width,.43,half+.13,.53,dark)
        block(s,0,2.71,.65,.28,-.27,.30,body)
    sleeve(s,.30,2.73,3.16,'7F929E');sleeve(s,.365,2.89,3.04,dark)
    sleeve(s,.205,3.12,6.00,'C6D1D5',gloss=.68)
    v,t,col,g=s.finish();v[:,2]*=sign
    return v,t,col,g

def dimensions(c,z):
    trans=smooth((np.abs(z)-c['shoulder'])/(1.50-c['shoulder']))
    width=c['width']+(c['end']-c['width'])*trans
    depth=width if c['section']=='round' else c['depth']+(.13*smooth((abs(z)-1.17)/.20) if c.get('tabs') else np.zeros_like(z))
    return width,depth
def specimen(c):
    s=Surface();flags=[]
    def patch(x,y,z,sign):
        nonlocal flags
        base=np.tile(rgb(c['color']),(z.size,1));xx=x.ravel();zz=z.ravel()
        name=c['surface']
        texture=np.ones_like(zz)
        if name=='weave':
            u=(xx+zz)*26;v=(xx-zz)*26
            warp=np.floor((xx+.03)*11).astype(int);weft=np.floor(zz*11).astype(int)
            top=((warp-weft)%4)<2
            arch=np.where(top,np.sin(np.pi*((xx+.03)*11%1)),np.sin(np.pi*(zz*11%1)))
            texture+=.35*(arch-.55)+np.where(top,.09,-.09)
        if name=='fiber':texture+=.12*np.cos(xx*113)+.065*np.sin(xx*60+zz*2.2)
        if name in ['brush','brass','copper']:texture+=.010*np.cos(zz*46+xx*2)+.004*np.sin(xx*29)
        base*=texture[:,None]
        if c.get('tabs'):base[abs(zz)>1.24]=rgb('9D8D76')
        gl={'copper':.8,'brass':.7,'brush':.61,'porcelain':.34,'satin':.34,'weave':.35}.get(name,.13)
        s.add(np.stack((x,y,z),-1),grid_faces(*z.shape),base,gl)
        flags.extend([sign]*z.size)
    for sign in [-1,1]:
        stations=np.linspace(-END,c['z'],57) if sign<0 else np.linspace(c['z'],END,57)
        w,d=dimensions(c,stations);w=w[:,None]/2;d=d[:,None]/2
        if c['section']=='round':
            a=np.linspace(0,2*np.pi,65)[None,:]
            x=w*np.cos(a);y=d*np.sin(a);z=np.broadcast_to(stations[:,None],x.shape)
            patch(x,y,z,sign)
            outline=np.column_stack((x[-1 if sign<0 else 0],y[-1 if sign<0 else 0]))
        else:
            # Broad front and rear have enough material-coordinate samples to resolve the weave.
            rounding=.19 if c['section']=='square' else .045
            corners=[(-1+rounding,-1),(1-rounding,-1),(1,-1+rounding),(1,1-rounding),(1-rounding,1),(-1+rounding,1),(-1,1-rounding),(-1,-1+rounding)]
            for i,(x0,y0) in enumerate(corners):
                x1,y1=corners[(i+1)%8];f=np.linspace(0,1,51 if i in [0,4] else 5)[None,:]
                x=w*(x0+f*(x1-x0));y=d*(y0+f*(y1-y0));z=np.broadcast_to(stations[:,None],x.shape)
                patch(x,y,z,sign)
            outline=np.asarray(corners)*np.array([w[-1 if sign<0 else 0,0],d[-1 if sign<0 else 0,0]])
        # Each seam cap follows the same corrugation as the boundary. Fan triangles are used
        # only on round specimens; flat specimens use a grid to resolve the irregular edge.
        if c['section']=='round':
            ring=outline[:-1];cap=np.vstack(([0.,0.],ring));tris=[(0,i+1,(i+1)%len(ring)+1) for i in range(len(ring))]
            for station in [c['z'],sign*END]:
                capw,capd=dimensions(c,np.array([station]));v=cap*np.array([float(capw[0])/(2*w[-1 if sign<0 else 0,0]),float(capd[0])/(2*d[-1 if sign<0 else 0,0])])
                s.add(np.column_stack((v,np.full(len(v),station))),tris,rgb(c['color'])*.78,.12);flags.extend([sign]*len(v))
        else:
            # Slice a rounded rectangle into transverse strips, including its beveled corners.
            for station in [c['z'],sign*END]:
                ww,dd=dimensions(c,np.array([station]));u=np.unique(np.r_[np.linspace(-1+rounding,1-rounding,51),-1,1])
                yedge=1-np.maximum(abs(u)-(1-rounding),0)
                x=np.tile(u*ww[0]/2,(2,1));y=np.array([-yedge,yedge])*dd[0]/2
                v=np.stack((x,y,np.full(x.shape,station)),axis=-1)
                s.add(v,grid_faces(2,len(u)),rgb(c['color'])*.78,.10);flags.extend([sign]*x.size)
    v,t,col,g=s.finish()
    return v,t,col,g,np.array(flags)
def pose(c,rest,side,frame):
    """Integrate local axial stretch in material coordinates; both embedded ends remain rigid."""
    event=c['t']*FPS
    load=smooth((frame-10)/(event-11))
    z=rest[:,2]; center=c['z']; end=GRIP-.04
    grid=np.linspace(-END,END,521);window=1-smooth((abs(grid)-1.13)/(end-1.13))
    if c['behavior']=='neck':
        field=.090*load*window+1.32*smooth((load-.28)/.72)*np.exp(-.5*((grid-center)/.26)**2)*window
    elif c['behavior']=='elastic':
        field={'p_silicone':.47,'p_tpu':.38,'p_epdm':.34}[c['id']]*load*window
    else:field=(.009 if c['family']=='陶瓷' else .022)*load*window
    strain=np.interp(z,grid,field)
    integral=np.r_[0,np.cumsum((field[:-1]+field[1:])*.5*np.diff(grid))]
    lift=float(integral[-1]);world=rest.copy();world[:,:2]/=np.sqrt(1+strain[:,None]);world[:,2]+=np.interp(z,grid,integral)
    # Material-coordinate seam relief vanishes towards the ends; opposing caps match before failure.
    x=rest[:,0];y=rest[:,1]
    rough=.015 if c['family']=='陶瓷' else .032 if c['family']=='复材' else .008
    shape=.065*x+rough*(np.sin(11*x)+.36*np.sin(19*x+4*y))
    world[:,2]+=shape*(1-smooth(abs(z-center)/.32))
    if frame>=event:
        if c['behavior']=='elastic':
            opening=.13+(.88*lift-.13)*smooth((frame-event)/13)
        elif c['behavior']=='neck':opening=.13
        else:opening= .084 if c['family']=='复材' else .069
        # A small final actuator increment supplies the gap not supplied by stored extension.
        advance=.044 if c['family']=='陶瓷' else .024 if c['behavior']=='brittle' else 0.
        lift+=advance
        weight=1-smooth(abs(z-center)/np.where(side<0,center+end,end-center))
        world[:,2]+=side*(opening-advance)/2*weight+np.where(side>0,advance,0)
        if c['behavior']=='elastic':
            # Reconstruct lateral recovery from the derivative of the displaced axial map.
            span=np.where(side<0,center+end,end-center)
            u=np.clip(abs(z-center)/span,0,1)
            relaxed_stretch=1+strain-opening*.5*6*u*(1-u)/span
            world[:,:2]=rest[:,:2]/np.sqrt(relaxed_stretch[:,None])
    return world,lift

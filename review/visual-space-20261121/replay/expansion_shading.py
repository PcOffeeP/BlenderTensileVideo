"""CPU z-buffer drawing for the synthetic mesh surface arrays."""
import ctypes, json, subprocess, sys
from pathlib import Path
import numpy as np
from PIL import Image
from model import HERE, CASES, FRAMES, FPS, unit
W=900
lib=ctypes.CDLL(str(HERE/'raster.dylib'))
lib.triangles.argtypes=[ctypes.c_void_p]*2+[ctypes.c_int]*3+[ctypes.c_void_p]*3
lib.triangles.restype=None

def background(c):
    palette={'cream':([202,198,181],[147,151,148]),'slate':([104,126,139],[53,71,85]),'green':([185,200,191],[114,140,139])}
    a,b=np.asarray(palette[c['frame']],float)
    y,x=np.mgrid[0:W,0:W]/W
    v=np.clip(.20+.44*y+.29*x+.22*((x-.42)**2+(y-.44)**2)-.12*np.exp(-((x-.24)**2+(y-.24)**2)/.14),0,1)
    rng=np.random.default_rng(413)
    return np.uint8(np.clip(a*(1-v[:,:,None])+b*v[:,:,None]+rng.normal(0,.66,(W,W,1)),0,255))
def normals(v,tri):
    xyz=v[tri]
    normal=np.cross(xyz[:,1]-xyz[:,0],xyz[:,2]-xyz[:,0])
    count=len(v);idx=tri.ravel()
    return unit(np.stack([np.bincount(idx,weights=np.repeat(normal[:,i],3),minlength=count) for i in range(3)],1))
def raster(v,t,col,g,axes,origin,ortho,im,depth):
    pos=(v-origin)@axes.T
    pos[:,:2]=pos[:,:2]*W/ortho+W/2
    n=normals(v,t)@axes.T
    n=np.where(n[:,2:3]<0,-n,n)
    key=np.clip(n@unit(np.array([-.57,-.70,.51])),0,1)
    rim=np.clip(n@unit(np.array([.85,.12,.44])),0,1)
    view=np.clip(n[:,2],0,1)
    reflection=2*view[:,None]*n-np.array([0,0,1])
    strip=np.exp(-((reflection[:,0]+.48)/.25)**2-((reflection[:,1]+.22)/1.42)**4)
    rimstrip=np.exp(-((reflection[:,0]-.67)/.20)**2-((reflection[:,1]-.15)/.90)**4)
    diffuse=.60+.39*key+.14*rim
    colors=col*(diffuse[:,None]+.09*view[:,None])+((80*strip+40*rimstrip+13*(1-view)**4)*g)[:,None]
    arrays=[np.ascontiguousarray(a,dtype=d) for a,d in [(pos,'float64'),(t,'int32'),(colors,'float64')]]
    lib.triangles(im.ctypes.data,depth.ctypes.data,W,W,len(t),*[a.ctypes.data for a in arrays])

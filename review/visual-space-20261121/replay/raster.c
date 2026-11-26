#include <math.h>
#include <stdint.h>
#include <stdlib.h>
// Orthographic z-buffer. Interpolate vertex lighting in screen space.
void triangles(uint8_t *rgb, float *zbuf, int w, int h, int n, const double *xyz, const int *idx, const double *color) {
 for(int t=0;t<n;t++) {
  int i=idx[t*3],j=idx[t*3+1],k=idx[t*3+2];
  const double *a=xyz+3*i,*b=xyz+3*j,*c=xyz+3*k;
  double det=(b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0]);
  if(fabs(det)<1e-9) continue;
  int x0=fmax(0,floor(fmin(a[0],fmin(b[0],c[0])))), x1=fmin(w-1,ceil(fmax(a[0],fmax(b[0],c[0]))));
  int y0=fmax(0,floor(fmin(a[1],fmin(b[1],c[1])))), y1=fmin(h-1,ceil(fmax(a[1],fmax(b[1],c[1]))));
  for(int y=y0;y<=y1;y++) for(int x=x0;x<=x1;x++) {
   double u=((x+.5-a[0])*(c[1]-a[1])-(y+.5-a[1])*(c[0]-a[0]))/det;
   double v=((b[0]-a[0])*(y+.5-a[1])-(b[1]-a[1])*(x+.5-a[0]))/det;
   double q=1-u-v;
   if(u<0||v<0||q<0) continue;
   double z=q*a[2]+u*b[2]+v*c[2];int pix=y*w+x;
   if(z<zbuf[pix]) continue;
   zbuf[pix]=(float)z;
   for(int l=0;l<3;l++) rgb[3*pix+l]=(uint8_t)fmin(255,fmax(0,q*color[3*i+l]+u*color[3*j+l]+v*color[3*k+l]));
  }
 }
}

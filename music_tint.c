/* RGB24 artwork -> one soft-focus 4:3 field per cover, never per frame.
 * All input is fixed-size RGB from the unprivileged decoder. */
#include <stdint.h>
#include <math.h>
enum { TW=192, TH=144, TN=TW*TH*3 };
static int edge(int x,int length){return x<0?0:x>=length?length-1:x;}
void music_tint(const uint8_t *rgb,uint8_t *dst,uint32_t tone){
    uint8_t tmp[TN];
    for(int y=0;y<TH;y++)for(int x=0;x<TW;x++)for(int c=0;c<3;c++){
        int sum=0;
        for(int i=0;i<4;i++)for(int j=0;j<4;j++)sum+=rgb[3*((96+y*4+i)*768+x*4+j)+c];
        dst[(y*TW+x)*3+c]=sum/16;
    }
    for(int pass=0;pass<3;pass++){
        int r=pass==2?3:5;
        for(int y=0;y<TH;y++)for(int x=0;x<TW;x++)for(int c=0;c<3;c++){
            int sum=0;
            for(int j=-r;j<=r;j++)sum+=dst[3*(y*TW+edge(x+j,TW))+c];
            tmp[3*(y*TW+x)+c]=sum/(2*r+1);
        }
        for(int y=0;y<TH;y++)for(int x=0;x<TW;x++)for(int c=0;c<3;c++){
            int sum=0;
            for(int j=-r;j<=r;j++)sum+=tmp[3*(edge(y+j,TH)*TW+x)+c];
            dst[3*(y*TW+x)+c]=sum/(2*r+1);
        }
    }
    for(int y=0;y<TH;y++)for(int x=0;x<TW;x++){
        float u=(float)x/TW,v=(float)y/TH;
        float dx=u-.27f,dy=v-.38f;
        float focus=fmaxf(0,1-2.8f*dx*dx-2.6f*dy*dy);
        float side=fminf(1,fmaxf(0,(u-.39f)*3.5f));
        float bottom=fminf(1,fmaxf(0,(v-.47f)*1.9f));
        float shade=(1-.34f*side*side*(3-2*side))*(1-.53f*bottom*bottom*(3-2*bottom));
        float light=.20f+.24f*focus-.105f*v;
        uint8_t *p=dst+3*(y*TW+x);
        float gray=(p[0]+2*p[1]+p[2])*.25f;
        for(int i=0;i<3;i++){
            float col= ((tone>>(16-8*i))&255)*(.20f+.37f*focus);
            float val=6+(i*2)+col+light*(p[i]*1.32f-.32f*gray);
            p[i]=(uint8_t)fminf(145,fmaxf(6,val*shade));
        }
    }
}

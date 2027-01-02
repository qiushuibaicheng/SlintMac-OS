/* Included after Surface in rkfx.h. Physical coordinates at 1.8x on RK3528.
 * All reads are from bundled icons or local scratch, never scanout memory.
 * The caller serializes draws and sets first on each repurposed surface. */
#ifndef RK_DOCK_H
#define RK_DOCK_H
#include <sys/stat.h>
#include <arm_neon.h>

enum {
    DK_COUNT=9, DK_PIXELS=8*224*224+192*192,
    DK_LEFT=304, DK_RIGHT=1744, DK_TOP=1312, DK_BOTTOM=1492,
    DK_GROUPS=41 /* 158.4px plus alignment to four pixels at either edge */
};
static uint32_t dock_icons[DK_PIXELS] __attribute__((aligned(64)));

/* Round a*b/255 exactly, including the opaque endpoint. */
static inline uint8x16_t dock_product(uint8x16_t a,uint8x16_t b){
    uint16x8_t l=vmull_u8(vget_low_u8(a),vget_low_u8(b));
    uint16x8_t h=vmull_u8(vget_high_u8(a),vget_high_u8(b));
    return vcombine_u8(vraddhn_u16(l,vrshrq_n_u16(l,8)),
                       vraddhn_u16(h,vrshrq_n_u16(h,8)));
}

static int dock_load(void){
    static int loaded;
    if(loaded)return 0;
    int fd=open("assets/dock.rgba",O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK);
    if(fd<0)return -1;
    struct stat st;
    if(fstat(fd,&st)||!S_ISREG(st.st_mode)||st.st_uid|| (st.st_mode&022) ||
       st.st_size!=(off_t)sizeof(dock_icons)){close(fd);return -1;}
    uint8_t *p=(uint8_t *)dock_icons;
    size_t left=sizeof(dock_icons);
    while(left){
        ssize_t n=read(fd,p,left);
        if(n<0&&errno==EINTR)continue;
        if(n<=0){close(fd);return -1;}
        p+=n;left-=(size_t)n;
    }
    close(fd);
    /* Straight RGBA -> premultiplied BGRA before interpolation. */
    for(int i=0;i<DK_PIXELS;i+=16){
        p=(uint8_t *)(dock_icons+i);
        uint8x16x4_t v=vld4q_u8(p);
        uint8x16_t r=dock_product(v.val[0],v.val[3]);
        v.val[0]=dock_product(v.val[2],v.val[3]);
        v.val[1]=dock_product(v.val[1],v.val[3]);
        v.val[2]=r;
        vst4q_u8(p,v);
    }
    loaded=1;
    return 0;
}

typedef struct {
    uint8x16_t index,weight;
    int base;
} DockGroup;
typedef struct {
    const uint32_t *pixels;
    int size,x,y,end,groups,v0,step;
    DockGroup tap[DK_GROUPS];
} DockSprite;

static inline int dock_coord(int fixed,int size){
    int max=(size-1)*256-1;
    return fixed<0?0:((fixed+128)>>8)>max?max:(fixed+128)>>8;
}

typedef struct {float x,y,side;} DockShape;
static inline DockShape dock_shape(int i,int focal){
    float center=1024.f+(i-4)*154.8f;
    float distance=(center-focal)/154.8f;
    float a=fabsf(distance), w=fmaxf(0,1-a/1.55f);
    float swell=37.8f*w*w*(3-2*w);
    float shift=fminf(1,fmaxf(-1,distance))*fminf(1,fmaxf(0,2.1f-a))*18.f;
    float side=120.6f+swell;
    return (DockShape){center+shift-.5f*side,1370.4f-1.42f*swell,side};
}

static void dock_layout(DockSprite *d,int i,DockShape shape,int left,int right){
    float x=shape.x,y=shape.y,side=shape.side;
    int origin=(int)x&~3,x0=origin,x1=((int)ceilf(x+side)+3)&~3;
    if(x0<left)x0=left;
    if(x1>right)x1=right;
    d->groups=(x1-x0)/4;
    if(d->groups<=0||d->groups>DK_GROUPS){d->groups=0;return;}
    d->x=x0;d->y=(int)y;d->end=(int)ceilf(y+side);
    d->pixels=dock_icons+i*224*224-(i>4?(224*224-192*192):0);
    int size=d->size=i==4?192:224;
    float scale=size/side;
    d->step=(int)lroundf(scale*65536.f);
    d->v0=(int)lroundf(((d->y+.5f-y)*scale-.5f)*65536.f);
    // Anchor the fixed-point phase to the icon, not the dirty clip boundary.
    int u=(int)lroundf(((origin+.5f-x)*scale-.5f)*65536.f)+(x0-origin)*d->step;
    /* The largest scale is 224/120.6 < 2. Four successive outputs need
     * at most eight consecutive source pixels including the right taps. */
    for(int j=0;j<d->groups;j++){
        uint32_t idx[4],wx[4];
        int base=dock_coord(u,size)>>8;
        if(base>size-8)base=size-8;
        d->tap[j].base=base;
        for(int k=0;k<4;k++,u+=d->step){
            int q=dock_coord(u,size);
            idx[k]=0x03020100u+((q>>8)-base)*0x04040404u;
            wx[k]=(q&255)*0x01010101u;
        }
        d->tap[j].index=vreinterpretq_u8_u32(vld1q_u32(idx));
        d->tap[j].weight=vreinterpretq_u8_u32(vld1q_u32(wx));
    }
}

/* a + round((b-a)*w/256). Wrapping subtraction and narrowing preserve
 * the low byte of a negative delta, just as a signed lerp would. */
static inline uint8x16_t dock_lerp(uint8x16_t a,uint8x16_t b,uint8x16_t w){
    uint16x8_t l=vmull_u8(vget_low_u8(b),vget_low_u8(w));
    uint16x8_t h=vmull_u8(vget_high_u8(b),vget_high_u8(w));
    l=vmlsl_u8(l,vget_low_u8(a),vget_low_u8(w));
    h=vmlsl_u8(h,vget_high_u8(a),vget_high_u8(w));
    return vaddq_u8(a,vcombine_u8(vrshrn_n_u16(l,8),vrshrn_n_u16(h,8)));
}
static inline void dock_row(uint32_t *row,int y,const DockSprite *d){
    if(!d->groups||y<d->y||y>=d->end)return;
    int q=dock_coord(d->v0+(y-d->y)*d->step,d->size);
    const uint32_t *p=d->pixels+(q>>8)*d->size;
    uint8x16_t wy=vdupq_n_u8(q&255);
    const uint8x16_t alphas={3,3,3,3,7,7,7,7,11,11,11,11,15,15,15,15};
    for(int j=0;j<d->groups;j++){
        const DockGroup *g=d->tap+j;
        const uint8_t *a=(const uint8_t *)(p+g->base),*b=a+d->size*4;
        uint8x16x2_t v;
        v.val[0]=dock_lerp(vld1q_u8(a),vld1q_u8(b),wy);
        v.val[1]=dock_lerp(vld1q_u8(a+16),vld1q_u8(b+16),wy);
        uint8x16_t l=vqtbl2q_u8(v,g->index);
        uint8x16_t r=vqtbl2q_u8(v,vaddq_u8(g->index,vdupq_n_u8(4)));
        uint8x16_t fg=dock_lerp(l,r,g->weight);
        uint8x16_t inv=vmvnq_u8(vqtbl1q_u8(fg,alphas));
        uint8_t *out=(uint8_t *)(row+d->x+4*j);
        vst1q_u8(out,vaddq_u8(fg,dock_product(vld1q_u8(out),inv)));
    }
}

static void dock_draw(Surface *s,int first,int focal,int light){
    static struct {
        const Surface *s;
        int focal,level,light;
    } history[3];
    int slot=0;
    for(int i=0;i<3;i++){
        if(!history[i].s||history[i].s==s){slot=i;break;}
    }
    int brightness=shown_light<20?20:shown_light>100?100:shown_light;
    int level=(100-brightness)*65535*78/10000>>8;
    if(focal<327)focal=327;
    if(focal>1721)focal=1721;
    first|=history[slot].s!=s || history[slot].level!=level;
    DockShape shapes[DK_COUNT];
    for(int i=0;i<DK_COUNT;i++)shapes[i]=dock_shape(i,focal);
    int left=DK_LEFT,right=DK_RIGHT,top=DK_TOP,bottom=DK_BOTTOM;
    if(!first&&history[slot].light==light){
        int old=history[slot].focal;
        if(old==focal)return;
        // Include both footprints even for a jump or reversal. Compare the
        // fractional coordinates too: a subpixel shift changes the taps.
        left=DK_RIGHT;right=DK_LEFT;top=DK_BOTTOM;bottom=DK_TOP;
        for(int i=0;i<DK_COUNT;i++){
            DockShape a=dock_shape(i,old),b=shapes[i];
            if(a.x==b.x && a.y==b.y && a.side==b.side)continue;
            int lo=(int)fminf(a.x,b.x)&~15;
            int hi=((int)ceilf(fmaxf(a.x+a.side,b.x+b.side))+15)&~15;
            int y0=(int)fminf(a.y,b.y);
            int y1=(int)ceilf(fmaxf(a.y+a.side,b.y+b.side));
            if(lo<left)left=lo;
            if(hi>right)right=hi;
            if(y0<top)top=y0;
            if(y1>bottom)bottom=y1;
        }
        if(left>=right)return;
        if(left<DK_LEFT)left=DK_LEFT;
        if(right>DK_RIGHT)right=DK_RIGHT;
        if(top<DK_TOP)top=DK_TOP;
        if(bottom>DK_BOTTOM)bottom=DK_BOTTOM;
    }
    history[slot].s=s;history[slot].focal=focal;
    history[slot].level=level;history[slot].light=light;
    DockSprite sprites[DK_COUNT];
    for(int i=0;i<DK_COUNT;i++)dock_layout(sprites+i,i,shapes[i],left,right);
    uint32_t base[W];
    uint32_t fill=light?0xffd8e1f4u:0xff2b3754u;
    uint32_t divider=light?0xffbac5d8u:0xff4f5971u;
    for(int x=left;x<right;x++)base[x]=x>=337&&x<1711?fill:0;
    uint32_t dim=(uint32_t)level<<24;
    #pragma omp parallel num_threads(4)
    {
        if(first){
            #pragma omp for schedule(static)
            for(int y=0;y<H;y++){
                uint32_t *out=(uint32_t *)(s->map+(size_t)y*s->pitch);
                // The Dock pass below overwrites the entire interior.
                int band=y>=DK_TOP && y<DK_BOTTOM;
                int end=band?DK_LEFT:W;
                for(int x=0;x<end;x+=4)vst1q_u32(out+x,vdupq_n_u32(dim));
                if(band)for(int x=DK_RIGHT;x<W;x+=4)vst1q_u32(out+x,vdupq_n_u32(dim));
            }
        }
        #pragma omp for schedule(static)
        for(int y=top;y<bottom;y++){
            uint32_t row[W];
            if(y<1369)memset(row+left,0,(right-left)*4);
            else{
                memcpy(row+left,base+left,(right-left)*4);
                if(y>=1378&&y<1489){
                    row[480]=row[481]=divider;
                    row[1409]=row[1410]=divider;
                }
            }
            for(int i=0;i<DK_COUNT;i++)dock_row(row,y,sprites+i);
            uint8_t *dst=s->map+(size_t)y*s->pitch;
            if(!level)memcpy(dst+left*4,row+left,(right-left)*4);
            else{
                uint8x8_t gain=vdup_n_u8(256-level);
                uint8x16_t black=vreinterpretq_u8_u32(vdupq_n_u32(dim));
                for(int x=left;x<right;x+=4){
                    uint8x16_t v=vld1q_u8((const uint8_t *)(row+x));
                    uint16x8_t l=vmull_u8(vget_low_u8(v),gain);
                    uint16x8_t h=vmull_u8(vget_high_u8(v),gain);
                    uint8x16_t rgb=vcombine_u8(vrshrn_n_u16(l,8),vrshrn_n_u16(h,8));
                    vst1q_u8(dst+x*4,vqaddq_u8(rgb,black));
                }
            }
        }
    }
}
#endif

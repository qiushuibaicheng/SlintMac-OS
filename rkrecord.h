/* Included after rkdock.h. The caller serializes prepare/draw/clear and
 * requests a full dimmer on first use of each surface or brightness change.
 * Lighting stays in screen space while the printed sleeve rotates beneath. */
#ifndef RK_RECORD_H
#define RK_RECORD_H

/* The TV compositor scales its own 16:9 ARGB canvas in the VOP. Never
 * size this drawing surface from the visible fbdev mode or its stride. */
#ifdef TV_WALL
enum { REC_CANVAS_W=2400, REC_CANVAS_H=1350, REC_Y=496, REC_BEAT_Y=826 };
#else
enum { REC_CANVAS_W=W, REC_CANVAS_H=H, REC_Y=612, REC_BEAT_Y=945 };
#endif
enum {
    REC_X=848, REC_R=272, REC_LEFT=711, REC_START=REC_LEFT&~3,
    REC_W=REC_X+REC_R-REC_START, REC_H=2*REC_R,
    REC_ART=768, REC_PAD=8, REC_STRIDE=REC_ART+2*REC_PAD
};
static uint32_t rec_image[REC_STRIDE*REC_STRIDE] __attribute__((aligned(64)));
/* These tables contain only geometry and lighting, never a user's cover. */
static uint32_t rec_glass[REC_H][REC_W],rec_gain[REC_H][REC_W];
static int rec_left[REC_H],rec_right[REC_H],rec_lit,rec_ready;

static inline float rec_sat(float t){return fminf(1.f,fmaxf(0.f,t));}
static inline float rec_line(float t){return rec_sat(1.f-fabsf(t));}

/* Store premultiplied specular light and the remaining weight of the print.
 * A transparent spindle, moulded inner rings and the thin cut rim share the
 * same antialiasing as the silhouette. Only computed on the first cover. */
static void rec_material(int row){
    float y=row+.5f-REC_R;
    int half=(int)ceilf(sqrtf((REC_R+.5f)*(REC_R+.5f)-y*y));
    if(half>REC_R)half=REC_R;
    int left=(REC_X-half)&~3,right=(REC_X+half+3)&~3;
    if(left<REC_START)left=REC_START;
    rec_left[row]=left;rec_right[row]=right;
    for(int x=left;x<right;x++){
        float dx=x+.5f-REC_X,r=sqrtf(dx*dx+y*y);
        float alpha=rec_sat(REC_R+.5f-r)*rec_sat(r-15.5f);
        if(!alpha||x<REC_LEFT)continue;
        float u=(.435f*dx+.900f*y)/r,v=(.900f*dx-.435f*y)/r;
        float beam=rec_line(2.1f*u),cross=rec_line(3.4f*v);
        float sheen=beam*beam+.48f*cross*cross;
        float rim=rec_sat(r-264.f),hub=rec_sat(45.f-r);
        float metal=rim+hub;
        float cut=rec_line((r-270.5f)*.95f)+rec_line((r-265.5f)*.86f)
                 +rec_line((r-43.f)*.9f)+rec_line(r-34.f)+rec_line((r-17.f)*.8f);
        float shadow=rec_line(r-268.5f)+rec_line(r-41.f)+rec_line((r-20.f)*.65f);
        float track=rec_sat((r-180.f)*.012f);
        float phase=r*.32f;
        float groove=rec_line(2.f*(phase-floorf(phase))-1.f)*(.015f+.037f*track);
        float shine=.015f+.165f*sheen+.36f*cut;
        float silver=metal*(.42f+.23f*sheen);
        float prism=(.040f+.12f*track+.20f*metal);
        float red=rec_line((u+.13f)*4.7f),green=rec_line(u*4.7f),blue=rec_line((u-.13f)*4.7f);
        float light=shine+silver;
        float tint=prism*fmaxf(red,fmaxf(green,blue));
        float print=rec_sat(1.f-light-tint-.24f*metal-.23f*shadow-groove);
        /* Let the background show through the clear hub and cut edge. */
        alpha*=1.f-hub*(.28f-.18f*cut)-rim*(.12f-.08f*cut);
        unsigned a=(unsigned)(alpha*255.f+.5f);
        unsigned k=(unsigned)(a*print);
        unsigned b=(unsigned)(a*rec_sat(light+blue*prism)+.5f);
        unsigned g=(unsigned)(a*rec_sat(light-.045f*silver+green*prism)+.5f);
        unsigned h=(unsigned)(a*rec_sat(light-.092f*silver+red*prism)+.5f);
        rec_glass[row][x-REC_START]=(a<<24)|(h<<16)|(g<<8)|b;
        rec_gain[row][x-REC_START]=k*0x00010101u;
    }
}

static void rec_clear(void){
    rec_ready=0;
    memset(rec_image,0,sizeof(rec_image));
}

static void rec_prepare(const unsigned char *rgb){
    if(!rgb){rec_clear();return;}
    #pragma omp parallel for num_threads(4) schedule(static)
    for(int y=0;y<REC_ART;y++){
        const uint8_t *src=rgb+y*REC_ART*3;
        uint8_t *dst=(uint8_t *)(rec_image+(y+REC_PAD)*REC_STRIDE+REC_PAD);
        for(int x=0;x<REC_ART;x+=16){
            uint8x16x3_t rgb3=vld3q_u8(src+x*3);
            uint8x16x4_t bgra;
            bgra.val[0]=rgb3.val[2];bgra.val[1]=rgb3.val[1];
            bgra.val[2]=rgb3.val[0];bgra.val[3]=vdupq_n_u8(0);
            vst4q_u8(dst+x*4,bgra);
        }
        if(!rec_lit&&y<REC_H)rec_material(y);
    }
    rec_lit=rec_ready=1;
}

/* Two adjacent texels per load. Unzip four such pairs to interpolate four
 * output pixels together, using the dock's byte-exact bilinear arithmetic. */
static inline uint8x16_t rec_sample(const uint32_t *p0,const uint32_t *p1,
                                   const uint32_t *p2,const uint32_t *p3,uint8x16_t w){
    uint32x4_t a=vcombine_u32(vld1_u32(p0),vld1_u32(p1));
    uint32x4_t b=vcombine_u32(vld1_u32(p2),vld1_u32(p3));
    return dock_lerp(vreinterpretq_u8_u32(vuzp1q_u32(a,b)),
                     vreinterpretq_u8_u32(vuzp2q_u32(a,b)),w);
}
static inline const uint32_t *rec_pixel(int u,int v){
    return rec_image+(v>>16)*REC_STRIDE+(u>>16);
}

static void mv_draw(Surface *s,int side,double stamp,int level);
static void rec_draw(Surface *s,int first,double angle,int mv,int side,double stamp){
    int brightness=shown_light<20?20:shown_light>100?100:shown_light;
    int level=(100-brightness)*65535*78/10000>>8;
    uint32_t dim=(uint32_t)level<<24;
    if(!isfinite(angle))angle=0;
    /* Inverse clockwise mapping in Q16.16, centred on pixel centres. The
     * aligned span includes at most 4 extra pixels (5.65 texels). Eight
     * padded texels on each side also cover the bilinear right/bottom tap. */
    const double scale=32768.0*REC_ART/REC_R;
    int c=(int)lround(cos(angle)*scale),t=(int)lround(sin(angle)*scale);
    const int mid=(REC_STRIDE-1)*32768;
    #pragma omp parallel num_threads(mv?4:3)
    {
        if(first){
            #pragma omp for schedule(static)
            for(int y=0;y<REC_CANVAS_H;y++){
                uint32_t *out=(uint32_t *)(s->map+(size_t)y*s->pitch);
                for(int x=0;x<REC_CANVAS_W;x+=4)vst1q_u32(out+x,vdupq_n_u32(dim));
            }
        }
        // The lyrics start beyond the disc's last column (1119). Use the
        // same team and scanout after the first-frame clear. One worker
        // paints the lyrics while the others take disjoint disc strips.
        #pragma omp single nowait
        {
            if(mv)mv_draw(s,side,stamp,level);
        }
        const uint8x16_t index={1,1,1,1,5,5,5,5,9,9,9,9,13,13,13,13};
        uint8x16_t black=vreinterpretq_u8_u32(vdupq_n_u32(dim));
        uint8x8_t gain=vdup_n_u8((uint8_t)(256-level));
        #pragma omp for schedule(dynamic,8)
        for(int row=0;row<REC_H;row++){
            if(!rec_ready)continue;
            uint8_t *dst=s->map+(size_t)(REC_Y-REC_R+row)*s->pitch;
            int x0=rec_left[row],dx=x0-REC_X,dy=row-REC_R;
            int u=mid+c*dx+t*dy+(c+t)/2,v=mid-t*dx+c*dy+(c-t)/2;
            for(int x=x0;x<rec_right[row];x+=4,u+=4*c,v-=4*t){
                const uint32_t *p0=rec_pixel(u,v),*p1=rec_pixel(u+c,v-t);
                const uint32_t *p2=rec_pixel(u+2*c,v-2*t),*p3=rec_pixel(u+3*c,v-3*t);
                uint32x4_t us={u,u+c,u+2*c,u+3*c},vs={v,v-t,v-2*t,v-3*t};
                uint8x16_t wx=vqtbl1q_u8(vreinterpretq_u8_u32(us),index);
                uint8x16_t wy=vqtbl1q_u8(vreinterpretq_u8_u32(vs),index);
                uint8x16_t top=rec_sample(p0,p1,p2,p3,wx);
                uint8x16_t bottom=rec_sample(p0+REC_STRIDE,p1+REC_STRIDE,
                                             p2+REC_STRIDE,p3+REC_STRIDE,wx);
                uint8x16_t art=dock_lerp(top,bottom,wy);
                uint8x16_t k=vreinterpretq_u8_u32(vld1q_u32(rec_gain[row]+(x-REC_START)));
                uint8x16_t base=vreinterpretq_u8_u32(vld1q_u32(rec_glass[row]+(x-REC_START)));
                uint8x16_t out=vqaddq_u8(base,dock_product(art,k));
                if(level){
                    uint16x8_t l=vmull_u8(vget_low_u8(out),gain);
                    uint16x8_t h=vmull_u8(vget_high_u8(out),gain);
                    out=vqaddq_u8(black,vcombine_u8(vrshrn_n_u16(l,8),vrshrn_n_u16(h,8)));
                }
                if(x<REC_LEFT)vst1q_lane_u32((uint32_t *)(dst+REC_LEFT*4),
                                              vreinterpretq_u32_u8(out),3);
                else vst1q_u8(dst+x*4,out);
            }
        }
    }
}
#endif

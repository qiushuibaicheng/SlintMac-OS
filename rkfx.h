/* Transient UI plane shared by rkcomp and rkstage. Only one holds DRM master.
 * No disk snapshots, new DRM clients, extra layers or modesets. The original
 * 2K fbdev buffer remains the live Slint target underneath each transition. */
#include <sys/socket.h>
#include <linux/fb.h>
#include <math.h>
#include <omp.h>
#include <arm_neon.h>
#define FW W
#define FH H
#define FBYTES ((size_t)FW*FH*4)
enum { F_HIDE=1, F_RESTORE, F_SWITCH, F_DRAG, F_MOVE, F_DROP, F_CANCEL, F_PAINT, F_PRIME, F_LAUNCH, F_DOCK, F_RELEASE, F_RECORD, F_PULSE, F_FINISH, F_WORDS, F_CLEAR };
typedef struct {int32_t x,y,w,h;} Box;
typedef struct {uint16_t x,n;} Span;
typedef struct {int32_t op,token; Box src,dst; int32_t dock,flags;} Motion;
typedef struct {uint32_t fb,argb,handle,pitch; size_t size; uint8_t *map;} Surface;
static struct {
    int sock,live,kind,token,side,painted,frames,late,hold,dirty,disabled;
    int max_gap,primed,fast,vop,prepared_vop,no_vop;
    unsigned wall_start;
    Span span[2][FH];int drawn[2];
    uint64_t seq,start_ns,last_ns;
    double begun,deadline,prepared,start_latency;
    uint32_t *scan,*a,*b,base;
    Surface buf[3];
    int staged,staged_light,intro,opening;
    int preparing,prepared_layer,live_step;
    uint32_t panel_body;
    pthread_t worker,desktop_reader;
    int reading_desktop;
    double captured_at;
    uint64_t intro_ns, intro_seq;
    int intro_late,intro_gap;
    Box staged_box;
    double feedback;
    Motion m;
    int saved;
    double saved_until;
    Box saved_box,dst;
} fx={.sock=-1};
#include "rkdock.h"
#include "rkrecord.h"
static int lens_ready,record_ready;
#ifdef FX_BACKDROP
// Only the independent compositor owns a background copy. A nonzero key
// would punch through black content to a nonexistent video layer.
#define UI_KEY 0
static uint32_t *backdrop;
static void backdrop_prepare(void);
static void backdrop_receive(int fd);
#else
#define UI_KEY KEY
#endif
static void music_erase(void);
// While sweeping, reuse the dimmer plane as an ARGB overlay with the same
// black attenuation. The live fb0, brightness setting and NV12 stay intact.
static int lens_commit(int side,int test){
    drmModeAtomicReq *r=drmModeAtomicAlloc();
    if(!r)return -1;
    int rc=!fx.buf[side].argb || place(r,shade,fx.buf[side].argb,W,H,3) ||
        add(r,shade,"alpha",65535) || motion_commit(r,test);
    drmModeAtomicFree(r);
    return rc;
}

static int fvalid(Box b){
    return b.x>=0 && b.y>=0 && b.w>=2 && b.h>=2 && b.w<=FW && b.h<=FH &&
           b.x<=FW-b.w && b.y<=FH-b.h;
}
static int fsurface(Surface *s){
    struct drm_mode_create_dumb d={.width=FW,.height=FH,.bpp=32};
    if(ioctl(dev,DRM_IOCTL_MODE_CREATE_DUMB,&d))return -1;
    s->size=d.size;s->handle=d.handle;s->pitch=d.pitch;
    if(d.pitch<FW*4 || (uint64_t)d.pitch*FH>d.size)return -1;
    struct drm_mode_map_dumb a={.handle=d.handle};
    if(ioctl(dev,DRM_IOCTL_MODE_MAP_DUMB,&a))return -1;
    s->map=mmap(NULL,d.size,PROT_READ|PROT_WRITE,MAP_SHARED,dev,a.offset);
    if(s->map==MAP_FAILED){s->map=NULL;return -1;}
    uint32_t hs[4]={d.handle},ps[4]={d.pitch},off[4]={0};
    (void)drmModeAddFB2(dev,FW,FH,DRM_FORMAT_ARGB8888,hs,ps,off,&s->argb,0);
    return drmModeAddFB2(dev,FW,FH,DRM_FORMAT_XRGB8888,hs,ps,off,&s->fb,0);
}
static int fswap(uint32_t id,int full,int test){
    drmModeAtomicReq *r=drmModeAtomicAlloc();
    if(!r)return -1;
    int rc=add(r,ui,"FB_ID",id)||add(r,ui,"SRC_W",(full?W:FW)<<16)||
           add(r,ui,"SRC_H",(full?H:FH)<<16);
    if(fx.vop)rc|=add(r,ui,"colorkey",UI_KEY)||place(r,shade,black,shade_w,shade_h,3)||dim(r,shown_light);
    if(!rc)rc=motion_commit(r,test);
    drmModeAtomicFree(r);
    return rc;
}
static void freply_token(int token,int status){
    int32_t out[]={token,status};
    (void)send(fx.sock,out,sizeof(out),MSG_DONTWAIT|MSG_NOSIGNAL);
}
static void freply(int status){freply_token(fx.token,status);}
// Desktop readback never owns either live overlay. A finger turning into a
// Dock sweep can therefore be served immediately, as can the video plane.
// Only a competing window capture or shutdown needs to join this reader.
static int desktop_done(int wait){
    if(!fx.reading_desktop)return 1;
    if(wait)pthread_join(fx.desktop_reader,NULL);
    else if(pthread_tryjoin_np(fx.desktop_reader,NULL))return 0;
    fx.reading_desktop=0;
    fx.prepared=fx.captured_at;
    return 1;
}
static void fclear(void){
    desktop_done(1);
    if(fx.scan)munmap(fx.scan,(size_t)W*H*4);
    fx.scan=NULL;
    for(int i=0;i<3;i++){
        Surface *s=&fx.buf[i];
        if(s->map)munmap(s->map,s->size);
        if(s->argb)drmModeRmFB(dev,s->argb);
        if(s->fb)drmModeRmFB(dev,s->fb);
        if(s->handle){
            struct drm_mode_destroy_dumb d={.handle=s->handle};
            ioctl(dev,DRM_IOCTL_MODE_DESTROY_DUMB,&d);
        }
        *s=(Surface){0};
    }
    free(fx.a);free(fx.b);fx.a=fx.b=NULL;
}
static int finit_buffers(void){
    if(fx.scan)return 0;
    int fd=open("/dev/fb0",O_RDONLY|O_CLOEXEC);
    if(fd<0)return -1;
    struct fb_var_screeninfo v;
    struct fb_fix_screeninfo f;
    if(ioctl(fd,FBIOGET_VSCREENINFO,&v)||ioctl(fd,FBIOGET_FSCREENINFO,&f)||
        v.xres!=W||v.yres!=H||v.bits_per_pixel!=32||v.xoffset||v.yoffset||
        f.line_length!=W*4||f.smem_len<W*H*4){close(fd);return -1;}
    fx.scan=mmap(NULL,W*H*4,PROT_READ,MAP_SHARED,fd,0);
    close(fd);
    if(fx.scan==MAP_FAILED){fx.scan=NULL;return -1;}
    fx.base=(uint32_t)prop(ui,"FB_ID")->orig;
    fx.a=calloc(FW*FH,4);fx.b=calloc(FW*FH,4);
    if(!fx.a||!fx.b||!fx.base||fsurface(&fx.buf[0])||fsurface(&fx.buf[1])||
       fswap(fx.buf[0].fb,0,1)||fswap(fx.base,1,1)){
        fclear();return -1;
    }
    return 0;
}
static void fgrab(uint32_t *restrict dst){
    #pragma omp parallel for num_threads(4) schedule(static)
    for(int y=0;y<FH;y++)memcpy(dst+y*FW,fx.scan+y*W,FW*4);
}
static void *read_desktop(void *unused){
    (void)unused;
    fgrab(fx.a);
    fx.captured_at=now();
    return NULL;
}
// With the three VOP layers already occupied, fold the black dimmer into a
// premultiplied background. Cluster0 is now free to crop, move and scale the
// foreground. A moving window costs one atomic update, no pixel copies.
enum { PANEL_W=704, PANEL_H=444, LAUNCH_STEPS=17, LAUNCH_WAIT=10 };
static int fplane(Box dest,int test){
    int layer=fx.opening?2:1;
    Box b=fx.kind==F_LAUNCH && fx.opening?(Box){0,0,PANEL_W,PANEL_H}:fx.m.src;
    if(!fx.buf[0].argb||!fx.buf[layer].argb)return -1;
    drmModeAtomicReq *r=drmModeAtomicAlloc();
    if(!r)return -1;
    int rc=add(r,ui,"FB_ID",fx.buf[0].argb)||add(r,ui,"colorkey",0)||
        add(r,shade,"FB_ID",fx.buf[layer].argb)||add(r,shade,"alpha",65535)||
        add(r,shade,"SRC_X",b.x<<16)||add(r,shade,"SRC_Y",b.y<<16)||
        add(r,shade,"SRC_W",b.w<<16)||add(r,shade,"SRC_H",b.h<<16)||
        add(r,shade,"CRTC_X",dest.x)||add(r,shade,"CRTC_Y",dest.y)||
        add(r,shade,"CRTC_W",dest.w)||add(r,shade,"CRTC_H",dest.h);
    if(!rc)rc=motion_commit(r,test);
    drmModeAtomicFree(r);
    return rc;
}
static inline uint8x16_t freduce(uint8x16_t v,uint8x8_t gain){
    return vcombine_u8(vrshrn_n_u16(vmull_u8(vget_low_u8(v),gain),8),
                      vrshrn_n_u16(vmull_u8(vget_high_u8(v),gain),8));
}
static uint32_t fcolor(uint32_t rgb);
static void flayer(int top){
    Box b=fx.m.src;
    int level=(100-shown_light)*65535*78/10000>>8;
    int cut=!top && (fx.kind==F_DRAG||fx.opening);
    const uint32_t *src=top==1 && fx.kind==F_LAUNCH?fx.scan:
                        top==1 && fx.kind==F_SWITCH?fx.b:fx.a;
    Surface *s=&fx.buf[top];
    int start=top?b.y:0, end=top?b.y+b.h:FH;
    int lo=top?(b.x&~15):0, hi=top?((b.x+b.w+15)&~15):FW;
    #pragma omp parallel for num_threads(4) schedule(static)
    for(int y=start;y<end;y++){
        // LinuxFB is uncached. One sequential burst into a private row is
        // substantially cheaper on A53 than interleaved NEON loads from fb0.
        uint32_t scratch[FW];
        const uint32_t *line=src+y*FW;
        if(src==fx.scan){
            memcpy(scratch+lo,line+lo,(hi-lo)*4);
            line=scratch;
        }
        uint8_t *out=s->map+y*s->pitch;
        int clear=cut && y>=b.y && y<b.y+b.h;
        uint8x8_t gain=vdup_n_u8(256-level);
#ifndef FX_BACKDROP
        uint8x16_t alpha=vdupq_n_u8(top?0:level);
#endif
        for(int x=lo;x<hi;x+=16){
            // The cutout is filled below. Only its unaligned edges need blending.
            if(clear && x>=b.x && x+16<=b.x+b.w)continue;
            uint8x16x4_t v=vld4q_u8((const uint8_t *)(line+x));
#ifdef FX_BACKDROP
            v.val[3]=vdupq_n_u8(255);
#else
            uint8x16_t clr=vorrq_u8(v.val[0],vorrq_u8(v.val[1],v.val[2]));
            v.val[3]=vorrq_u8(alpha,vcgtq_u8(clr,vdupq_n_u8(0)));
#endif
            if(level)for(int k=0;k<3;k++)v.val[k]=freduce(v.val[k],gain);
            vst4q_u8(out+4*x,v);
        }
        if(clear){
            uint32_t *p=(uint32_t *)out+b.x;
#ifdef FX_BACKDROP
            const uint32_t *base=backdrop+y*FW+b.x;
            int j=0;
            if(level){
                for(;j+16<=b.w;j+=16){
                    uint8x16x4_t v=vld4q_u8((const uint8_t *)(base+j));
                    for(int k=0;k<3;k++)v.val[k]=freduce(v.val[k],gain);
                    vst4q_u8((uint8_t *)(p+j),v);
                }
                for(;j<b.w;j++)p[j]=fcolor(base[j]);
            }else memcpy(p,base,b.w*4);
#else
            for(int j=0;j<b.w;j++)p[j]=(uint32_t)level<<24;
#endif
        }
    }
}
// Desktop touch-down builds a neutral window, never an app snapshot. Use
// the existing idle foreground surface; live updates only change VOP geometry.
static uint32_t fcolor(uint32_t rgb){
    unsigned gain=256-((100-shown_light)*65535*78/10000>>8);
    uint32_t out=0xff000000;
    for(int s=0;s<24;s+=8)out|=((((rgb>>s)&255)*gain+128)>>8)<<s;
    return out;
}
static void fpanel(int light){
    uint32_t rim=fcolor(light?0xaec7e2:0x62759a);
    uint32_t title=fcolor(light?0xf8f9fc:0x252a38);
    uint32_t body=fcolor(light?0xf2f4f9:0x181c28);
    fx.panel_body=body;
    uint32_t dots[]={fcolor(0xff6059),fcolor(0xffbd44),fcolor(0x29c840)};
    for(int y=0;y<PANEL_H;y++){
        uint32_t row[PANEL_W]={0};
        int d=y<PANEL_H/2?y:PANEL_H-1-y;
        int edge=d>=12?0:12-(int)sqrtf(144.f-(11-d)*(11-d));
        uint32_t fill=d==0?rim:y<33?title:body;
        for(int x=edge;x<PANEL_W-edge;x++)row[x]=fill;
        row[edge]=row[PANEL_W-1-edge]=rim;
        if(y>=11&&y<=21){
            int dx=(int)sqrtf(25.f-(y-16)*(y-16));
            for(int j=0;j<3;j++)
                for(int x=-dx;x<=dx;x++)row[19+26*j+x]=dots[j];
        }
        memcpy(fx.buf[2].map+y*fx.buf[2].pitch,row,sizeof(row));
    }
}
// The launch card is prepared on touch-down. Its icon is known only on
// release. Stamp one small square from the already premultiplied Dock atlas.
static void launch_icon(int dock){
    int slot=4+(int)lroundf((dock-FW/2)/154.8f);
    if(!lens_ready || slot<1 || slot>=DK_COUNT)return;
    const uint32_t *icon=dock_icons+slot*224*224-(slot>4?(224*224-192*192):0);
    int size=slot==4?192:224;
    enum { SIDE=96 };
    for(int y=0;y<SIDE;y++){
        uint32_t row[SIDE];
        const uint32_t *p=icon+((2*y+1)*size/(2*SIDE))*size;
        for(int x=0;x<SIDE;x++){
            uint32_t fg=p[(2*x+1)*size/(2*SIDE)], inv=255-(fg>>24);
            uint32_t tint=fcolor(fg);
            uint32_t color=0xff000000;
            for(int shift=0;shift<24;shift+=8){
                unsigned ch=((tint>>shift)&255)+(((fx.panel_body>>shift)&255)*inv+127)/255;
                color|=(ch>255?255:ch)<<shift;
            }
            row[x]=color;
        }
        memcpy(fx.buf[2].map+((PANEL_H-SIDE)/2+16+y)*fx.buf[2].pitch+
               4*((PANEL_W-SIDE)/2),row,sizeof(row));
    }
}
// Smoothly leave the slot, then settle by about 1% around the window center.
// Keep source and destination even for the scaler. Never grow beyond the CRTC.
static Box launch_box(Box b,int dock,int step){
    if(step>=LAUNCH_STEPS)return b;
    float t=(float)step/LAUNCH_STEPS;
    float q=1-t*(.54f+.46f*t);
    float size=1-q*q*(1.58f*q-.58f), move=1-q*q*q;
    int w=(int)(208+(b.w-208)*size+.5f)&~1;
    int h=(int)(132+(b.h-132)*size+.5f)&~1;
    if(w>FW)w=FW;
    if(h>FH)h=FH;
    int x=(int)(dock+(b.x+b.w*.5f-dock)*move-w*.5f+.5f)&~1;
    int y=(int)(1430+(b.y+b.h*.5f-1430)*move-h*.5f+.5f)&~1;
    return (Box){x<0?0:x+w>FW?FW-w:x,y<0?0:y+h>FH?FH-h:y,w,h};
}
// PAINT is a hint, not a fence. Reject the old wallpaper if the UI is still
// busy. Test interior points only; menu, clock and Dock updates don't count.
static int launch_changed(void){
    Box b=fx.m.src;
    for(int y=1;y<=3;y++){
        int changed=0;
        for(int x=1;x<=4;x++){
            int i=(b.y+b.h*(3*y)/10)*FW+b.x+b.w*x/5;
            changed+=!!((fx.a[i]^fx.scan[i])&0xf8f8f8);
        }
        if(changed<3)return 0;
    }
    return 1;
}
// During an outgoing transition only scanout 0 and 2 are live. Prepare
// the next image in RAM and on spare surface 1 while geometry keeps moving.
// The worker never submits DRM requests. Join before any reuse or shutdown.
static void *prepare_successor(void *unused){
    (void)unused;
    if(fx.kind==F_LAUNCH){
        // Read the new window once, directly into the idle scanout. Never
        // promote a launch to the reusable public-window cache.
        flayer(1);
    }else{
        fgrab(fx.b);
        if(fx.kind==F_SWITCH)flayer(1);
    }
    return NULL;
}
static int ffinish(int reason){
    if(fx.preparing){pthread_join(fx.worker,NULL);fx.preparing=0;}
    if(!fx.kind)return 0;
    int rc=0;
    if(fx.live){
        rc=fswap(fx.base,1,0);
        if(rc)rc=fswap(fx.base,1,0);
        if(rc){perror("FX restore");return -1;}
        fx.live=0;
    }
    if(fx.frames>1){
        double span=(fx.last_ns-(fx.intro && fx.intro_ns?fx.intro_ns:fx.start_ns))*1e-6;
        fprintf(stderr,"FX op=%d updates=%d late=%d gap=%d ms=%.2f first_ms=%.1f fast=%d end=%d vop=%d response=%.1f intro=%d wall_frames=%u full_ms=%.2f full_late=%d full_gap=%d content_step=%d\n",
           fx.kind,fx.frames,fx.late,fx.max_gap,(fx.last_ns-fx.start_ns)*1e-6,fx.start_latency,fx.fast,reason,fx.vop,fx.feedback?fx.feedback:fx.start_latency,fx.intro,background_updates()-fx.wall_start,
           span,fx.late+(fx.intro?fx.intro_late:0),
           fx.intro && fx.intro_gap>fx.max_gap?fx.intro_gap:fx.max_gap,fx.kind==F_LAUNCH?fx.live_step:0);
    }
    if(!reason && (fx.kind==F_HIDE || fx.kind==F_SWITCH) && ((fx.m.flags>>8)&255)){
        // Retain only the public panel's rectangle in the spare work buffer.
        // Scrub everything outside it, including any underlying windows.
        Box b=fx.m.dst;
        memset(fx.a,0,(size_t)b.y*FW*4);
        for(int j=0;j<b.h;j++){
            uint32_t *p=fx.a+(b.y+j)*FW;
            memset(p,0,b.x*4);
            memset(p+b.x+b.w,0,(FW-b.x-b.w)*4);
        }
        memset(fx.a+(b.y+b.h)*FW,0,(size_t)(FH-b.y-b.h)*FW*4);
        uint32_t *tmp=fx.a;fx.a=fx.b;fx.b=tmp;
        fx.saved=(fx.m.flags>>8)&255;fx.saved_until=now()+5;fx.saved_box=b;
    }
    if(fx.kind==F_RECORD){
        music_erase();
        if(reason==3 || reason==1){printf("music-reset\n");fflush(stdout);}
    }
    if((!reason || fx.kind==F_LAUNCH) && fx.kind!=F_DOCK && fx.kind!=F_RECORD)freply(3);
    fx.kind=fx.vop=fx.prepared_vop=fx.opening=0;
    return 0;
}
static void intro_sample(uint64_t seq,uint64_t ns){
    if(!fx.intro_seq)fx.intro_ns=ns;
    else if(seq>fx.intro_seq){
        int gap=(int)(seq-fx.intro_seq);
        fx.intro_late+=gap-1;
        if(gap>fx.intro_gap)fx.intro_gap=gap;
    }
    fx.intro_seq=seq;
}
static int fpresent(void){
    if(fx.kind==F_DOCK || fx.kind==F_RECORD){
        if(lens_commit(fx.side,0))return -1;
        fx.vop=1;
    }else if(fx.vop && fx.kind==F_HIDE){
        // The outgoing pane was on Cluster0. Switch directly to the first
        // raster funnel frame and put the dimmer back in the same commit.
        if(fswap(fx.buf[fx.side].fb,0,0))return -1;
        fx.vop=0;
    }else if(fx.vop){
        if(fplane(fx.dst,0))return -1;
    }else if(fswap(fx.buf[fx.side].fb,0,0))return -1;
    fx.live=1;fx.side^=1;
    uint64_t seq,ns;
    if(!drmCrtcGetSequence(dev,crtc,&seq,&ns)){
        if(!fx.frames && fx.intro)intro_sample(seq,ns);
        if(!fx.frames){fx.start_ns=ns;fx.start_latency=(now()-fx.begun)*1000;}
        else if(fx.seq && seq>fx.seq){
            int gap=(int)(seq-fx.seq);
            fx.late+=gap-1;
            if(gap>fx.max_gap)fx.max_gap=gap;
        }
        fx.seq=seq;fx.last_ns=ns;
    }
    fx.frames++;
    return 0;
}
static inline float fsmooth(float t){
    t=t<0?0:t>1?1:t;
    return t*t*(3-2*t);
}
static inline void fline(uint32_t *line,const uint32_t *src,int n,int width){
    if(n==width){memcpy(line,src,n*4);return;}
    unsigned step=((unsigned)width<<16)/(unsigned)n;
    unsigned u=step>>1;
    for(int i=0;i<n;i++,u+=step)line[i]=src[u>>16];
}
enum { INTRO_STEPS=15 };
static Box finset(Box b,float amount);
static float retreat(int count){
    float u=(float)count/INTRO_STEPS;
    return .031f*u*(2.f-u);
}
// Copy just the visible parts of one background span. A displaced pane
// uncovers the static backdrop or the video key, never the old window.
static inline void fbackground(uint32_t *out,const uint32_t *bg,int y,
                               int left,int right,int cut_x,int cut_end){
    if(right<=left)return;
    int l=left>cut_x?left:cut_x, r=right<cut_end?right:cut_end;
    if(l>=r){
        memcpy(out+left,bg+left,(right-left)*4);
        return;
    }
    if(left<l)memcpy(out+left,bg+left,(l-left)*4);
#ifdef FX_BACKDROP
    memcpy(out+l,backdrop+y*FW+l,(r-l)*4);
#else
    (void)y;
    memset(out+l,0,(r-l)*4);
#endif
    if(r<right)memcpy(out+r,bg+r,(right-r)*4);
}
static void fdraw(float t){
    int k=fx.kind,hide=k==F_HIDE,restore_mode=k==F_RESTORE;
    Surface *buf=&fx.buf[fx.side];
    Box b=fx.m.src, dest=fx.dst;
    Box start=(hide && fx.intro)?finset(b,retreat(fx.intro)):b;
    const uint32_t *front=(hide||k==F_DRAG)?fx.a:fx.b;
    const uint32_t *back=(hide && fx.painted && !fx.fast)?fx.b:fx.a;
    if(hide||restore_mode){
        t=hide?t:1-t;
        dest=b;
        const int foot=FH-102;
        // Stretch toward the icon before the title bar lets go. The bottom
        // reaches the Dock early, so the last part pours into a fixed point.
        int top=start.y+(int)lroundf((foot-12-start.y)*fsmooth((t-.13f)/.87f));
        int low=start.y+start.h;
        int bottom=low+(int)lroundf((foot-low)*fsmooth(t/.85f));
        dest.y=top;
        dest.h=bottom>top?bottom-top:1;
    }else if(k==F_SWITCH){
        float v=1-fsmooth(t);
        int pad=(int)(b.w*.027f*v);
        dest=(Box){b.x+pad,b.y+(int)(b.h*.039f*v),b.w-2*pad,b.h-(int)(b.h*.045f*v)};
    }
    if((k==F_DRAG||k==F_SWITCH)&&!fx.no_vop){
        if(!fx.prepared_vop){
            // The hold frame, if active, is buf[0]. Keep it intact until the
            // first plane commit; it was premultiplied before acknowledging.
            if(!fplane(dest,1)){
                if(!fx.live)flayer(0);
                if(!fx.prepared_layer)flayer(1);
                fx.prepared_vop=1;
            }else{
                fx.no_vop=1;
                if(fx.vop){
                    // The outgoing surface is still visible. Restore it and
                    // the dimmer before reusing either buffer as a raster.
                    if(fswap(fx.base,1,0))return;
                    fx.live=fx.vop=0;
                }
                fprintf(stderr,"FX plane unavailable, using native raster\n");
            }
        }
        if(fx.prepared_vop){fx.vop=1;fx.dst=dest;return;}
    }
    // Each side gets a complete background on first use. After that only
    // pixels covered by its previous or current foreground can differ.
    // Keep exact spans because every row follows a different curve.
    Span *spans=fx.span[fx.side];
    int all=!fx.drawn[fx.side];
    fx.drawn[fx.side]=1;
    int cut=k==F_DRAG || (hide && (!fx.painted||fx.fast));
    #pragma omp parallel for num_threads(4) schedule(static)
    for(int y=0;y<FH;y++){
        int x=0,n=0,sy=0;
        if(y>=dest.y&&y<dest.y+dest.h){
            int j=y-dest.y;
            sy=b.y+j*b.h/dest.h;
            x=dest.x;n=dest.w;
            if(hide||restore_mode){
                // Each scanline follows the same eased path with a slight
                // delay toward the title bar. Close the waist before steering
                // the center. Warp the vertical sampling, keeping endpoints.
                float v=(float)j/(dest.h>1?dest.h-1:1);
                float pull=fsmooth((t-.29f*(1-v))/.71f);
                float slide=pull*(.84f+.16f*pull);
                float sample=v-.92f*t*(1-t)*v*(1-v);
                sy=b.y+(int)lroundf((b.h-1)*sample);
                n=start.w+(int)lroundf((22-start.w)*pull);
                int center=b.x+b.w/2;
                x=center+(int)lroundf((fx.m.dock-center)*slide)-n/2;
                if(x<0)x=0;
                if(x+n>FW)x=FW-n;
            }
            if(x<0||n<=0||x+n>FW||sy<0||sy>=FH)x=n=0;
        }
        Span old=spans[y];
        if(!all && !old.n && !n)continue;
        spans[y]=(Span){x,n};
        int left=0,right=FW;
        if(!all){
            left=old.n && (!n || old.x<x)?old.x:x;
            right=old.x+old.n>x+n?old.x+old.n:x+n;
        }
        const uint32_t *bg=back+y*FW;
        uint32_t *out=(uint32_t *)(buf->map+(size_t)y*buf->pitch);
        int cut_end=cut && y>=b.y && y<b.y+b.h ? b.x+b.w : 0;
        // Newly exposed rows need no scratch buffer. Keep scaled pixels in
        // cacheable RAM until the final sequential burst into scanout.
        if(!n){
            fbackground(out,bg,y,left,right,b.x,cut_end);
            continue;
        }
        uint32_t row[FW];
        fbackground(row,bg,y,left,x,b.x,cut_end);
        fline(row+x,front+sy*FW+b.x,n,b.w);
        fbackground(row,bg,y,x+n,right,b.x,cut_end);
        memcpy(out+left,row+left,(right-left)*4);
    }
}
static Box finset(Box b,float amount) {
    int x=2*(int)(b.w*amount*.5f+.5f), y=2*(int)(b.h*amount*.5f+.5f);
    if(b.w<=2*x || b.h<=2*y)return b;
    return (Box){b.x+x,b.y+y,b.w-2*x,b.h-2*y};
}
// An already primed outgoing pane responds while Slint lays out the next
// scene. Only the destination geometry changes until PAINT arrives.
static int fopening(void){
    Box dst=finset(fx.m.src,retreat(fx.intro+1));
    if((!fx.intro && fplane(dst,1))||fplane(dst,0))return -1;
    fx.live=fx.vop=1;
    uint64_t seq,ns;
    if(!drmCrtcGetSequence(dev,crtc,&seq,&ns))intro_sample(seq,ns);
    if(!fx.intro)fx.feedback=(now()-fx.begun)*1000;
    fx.intro++;
    return 0;
}
static int fstart(Motion m){
    desktop_done(1);
    if(ffinish(1))return -1;
    fx.token=m.token;
    fx.begun=now();
    if(fx.disabled||!fvalid(m.src)||!fvalid(m.dst)||m.dock<0||m.dock>=FW){freply(0);return 0;}
    if(finit_buffers()){
        fprintf(stderr,"FX unavailable\n");fx.disabled=1;freply(0);return 0;
    }
    fx.m=m;fx.kind=m.op;fx.dst=m.dst;fx.drawn[0]=fx.drawn[1]=0;
    fx.frames=fx.late=fx.max_gap=fx.hold=fx.painted=fx.dirty=0;fx.seq=0;
    fx.feedback=0;fx.intro=0;fx.wall_start=background_updates();
    fx.intro_seq=fx.intro_ns=0;
    fx.intro_gap=fx.intro_late=fx.prepared_layer=0;
    if(m.op==F_LAUNCH){
        fx.primed=fx.staged=fx.saved=0;
        fx.m.src=fx.m.dst;
        flayer(0);
        fx.fast=fx.painted=fx.vop=fx.opening=1;
        fx.live_step=0;
        launch_icon(m.dock);
        fx.deadline=fx.begun+.40;
        return 0;
    }
    int primed=m.token==fx.primed && now()-fx.prepared<=.85;
    if(!primed){
#ifdef FX_BACKDROP
        backdrop_prepare();
#endif
        fgrab(fx.a);
    }
    int ready=primed && fx.staged==1 && fx.staged_light==shown_light &&
        !memcmp(&fx.staged_box,&m.src,sizeof(Box));
    fx.staged=0;
    fx.primed=0;
    fx.fast=(m.op==F_HIDE && (m.flags&1)) ||
        ((m.op==F_RESTORE||m.op==F_SWITCH) && fx.saved && fx.saved==((m.flags>>16)&255)
         && now()<fx.saved_until && !memcmp(&m.src,&fx.saved_box,sizeof(Box)));
    fx.saved=0;
    fx.deadline=fx.begun+(m.op==F_DRAG?2.0:.7);
    if(fx.fast){fx.painted=1;freply(1);return 0;}
    if(m.op==F_DRAG){
        if(ready&&!fx.no_vop){
            fx.opening=1;
            if(!fplane(m.dst,1))fx.prepared_vop=1;
            else fx.opening=0;
        }
        fx.dirty=1;return 0;
    }
    if((m.op==F_SWITCH || m.op==F_HIDE) && ready && !fx.no_vop){
        fx.opening=1;
        // The two live layers are 0 and 2. Draw the first funnel frame
        // into the unused side before allowing side 0 to be overwritten.
        if(!fopening()){fx.side=1;freply(1);return 0;}
        fx.opening=0;
    }
    // Keep the outgoing scene on screen until Slint has laid out its successor.
    if(m.op==F_SWITCH && !fx.no_vop && fx.buf[0].argb && fx.buf[1].argb && !fplane(m.src,1)){
        // Hold the outgoing image, with the original dimmer removed. Do not
        // sample a partially updated LinuxFB again before PAINT.
        flayer(0);
        drmModeAtomicReq *r=drmModeAtomicAlloc();
        int err=!r||add(r,ui,"FB_ID",fx.buf[0].argb)||add(r,ui,"colorkey",0)||
            add(r,shade,"alpha",0)||motion_commit(r,0);
        if(r)drmModeAtomicFree(r);
        if(!err){fx.live=fx.vop=1;fx.side=1;freply(1);return 0;}
        fx.no_vop=1;
    }else if(m.op==F_SWITCH)fx.no_vop=1;
    Surface *s=&fx.buf[fx.side];
    #pragma omp parallel for num_threads(4) schedule(static)
    for(int i=0;i<FH;i++)memcpy(s->map+i*s->pitch,fx.a+i*FW,FW*4);
    if(fpresent()){
        fx.disabled=1;freply(0);return ffinish(2);
    }
    freply(1);
    fx.frames=0;fx.seq=0;
    return 0;
}
static int fpacket(Motion m){
    if(m.op==F_DOCK){
        if(!lens_ready || fx.disabled || (fx.kind && fx.kind!=F_DOCK) ||
           m.dock<327 || m.dock>1721 || (m.flags & ~1))return 0;
        if(!fx.kind){
            fx.kind=F_DOCK;fx.begun=now();fx.token=m.token;
            fx.primed=fx.staged=fx.painted=fx.fast=fx.hold=0;
            fx.frames=fx.late=fx.max_gap=fx.seq=0;
            fx.drawn[0]=fx.drawn[1]=fx.intro=0;
            fx.feedback=0;fx.wall_start=background_updates();
        }
        if(fx.token==m.token){
            if(!fx.frames || fx.m.dock!=m.dock || fx.m.flags!=m.flags)fx.dirty=1;
            fx.m=m;fx.deadline=now()+1.5;
        }
        return 0;
    }
    if(m.op==F_RELEASE){
        if(fx.kind==F_DOCK && fx.token==m.token)return ffinish(0);
        return 0;
    }
    if(m.op==F_PRIME){
        if(!fx.kind&&!fx.disabled&&!finit_buffers()){
#ifdef FX_BACKDROP
            backdrop_prepare();
#endif
            desktop_done(1);
            fx.primed=fx.staged=0;
            if((m.flags&2)&&!fx.no_vop&&fx.buf[0].argb&&fx.buf[1].argb&&fx.buf[2].argb){
                if(pthread_create(&fx.desktop_reader,NULL,read_desktop,NULL))return 0;
                fx.reading_desktop=1;
                fx.primed=m.token;
                fpanel(m.flags&4);
                fx.staged=2;fx.staged_light=shown_light;
                return 0;
            }
            fgrab(fx.a);fx.primed=m.token;fx.prepared=now();
            Box b=m.src;
            if((m.flags&1)&&!fx.no_vop&&fvalid(b)&&b.x+b.w<=W/2&&b.y+b.h<=H/2){
                if(!fx.buf[2].handle)(void)fsurface(&fx.buf[2]);
                if(fx.buf[2].argb && fx.buf[0].argb){
                    fx.m.src=fx.staged_box=(Box){b.x*2,b.y*2,b.w*2,b.h*2};
                    fx.staged_light=shown_light;
                    fx.opening=1;flayer(0);flayer(2);fx.opening=0;fx.staged=1;
                }
            }
        }
        return 0;
    }
    // Socket coordinates stay compatible with the 1024x768 v1 controller.
    if((m.op>=F_HIDE&&m.op<=F_MOVE)||m.op==F_LAUNCH){
        Box *boxes[]={&m.src,&m.dst};
        for(int i=0;i<2;i++){
            Box q=*boxes[i];
            if(q.x<0||q.x>=FW/2||q.y<0||q.y>=FH/2||q.w<1||q.w>FW/2||q.h<1||q.h>FH/2)return 0;
            *boxes[i]=(Box){q.x*2,q.y*2,q.w*2,q.h*2};
        }
        if(m.dock<0||m.dock>=FW/2)return 0;
        m.dock*=2;
    }
    if(m.op==F_LAUNCH){
        // Release timestamps are monotonic milliseconds modulo 2^31. A tap
        // faster than preparation or a delayed packet should draw directly.
        if(!desktop_done(0)){freply_token(m.token,3);return 0;}
        uint32_t sent=(uint32_t)m.flags, mask=0x7fffffff;
        uint32_t ready=(uint32_t)(uint64_t)(fx.prepared*1000);
        uint32_t current=(uint32_t)(uint64_t)(now()*1000);
        if(fx.kind||fx.disabled||fx.no_vop||fx.staged!=2||fx.staged_light!=shown_light||
           m.token!=fx.primed||((sent-ready)&mask)>850||((current-sent)&mask)>24||
           !fvalid(m.dst)||m.dock<160||m.dock>FW-160){
            // A late decorative hint is not a failed compositor. Release only
            // its token so the next press can prime or start a Dock sweep.
            fprintf(stderr,"FX launch fallback stage=%d capture_age_ms=%d delay_ms=%u\n",
                    fx.staged,(int32_t)((sent-ready)<<1)/2,(current-sent)&mask);
            freply_token(m.token,3);
            return 0;
        }
        return fstart(m);
    }
    if(m.op>=F_HIDE&&m.op<=F_DRAG)return fstart(m);
    if(!fx.kind||fx.kind==F_RECORD||fx.kind==F_DOCK||m.token!=fx.token)return 0;
    if(m.op==F_CANCEL)return ffinish(1);
    if(m.op==F_MOVE&&fx.kind==F_DRAG&&fvalid(m.dst)&&!fx.hold){
        if(memcmp(&fx.dst,&m.dst,sizeof(Box)))fx.dirty=1;
        fx.dst=m.dst;fx.deadline=now()+2;
    }else if(m.op==F_DROP&&fx.kind==F_DRAG){
        fx.hold=1;fx.deadline=now()+.28;
    }else if(m.op==F_PAINT){
        if(fx.kind==F_DRAG)return ffinish(0);
        if(fx.kind==F_LAUNCH){fx.hold=1;return 0;}
        if(fx.preparing)return 0;
        if(!fx.painted){
            if(fx.opening && fx.live && (fx.kind==F_HIDE||fx.kind==F_SWITCH) &&
               !pthread_create(&fx.worker,NULL,prepare_successor,NULL)){
                fx.preparing=1;
                return 0;
            }
            fx.opening=0;
            fgrab(fx.b);
            fx.painted=1;
        }
        freply(2);
    }
    return 0;
}
#include "rkmusic.h"
// Dock and music share the ARGB capability, but not each other's assets.
static void fx_layers(void){
    if(lens_commit(0,1)||lens_commit(1,1))return;
    // The first press has the same budget as every other press. Map the
    // spare VOP surface and fault in the background before accepting input.
    // These are private, unused buffers; do not read the desktop at startup.
    if(!fx.buf[2].handle)(void)fsurface(&fx.buf[2]);
    if(fx.buf[2].argb){
        #pragma omp parallel for num_threads(4) schedule(static)
        for(int y=0;y<FH;y++){
            memset(fx.buf[0].map+y*fx.buf[0].pitch,0,FW*4);
            if(y<PANEL_H)memset(fx.buf[2].map+y*fx.buf[2].pitch,0,PANEL_W*4);
        }
    }
    lens_ready=access("/run/slint-os/no-dock-layer",F_OK) && !dock_load();
    record_ready=access("/run/slint-os/no-record-layer",F_OK);
    if(record_ready){pet_load();mv_load();}
}
static void fx_ready(void){
    printf("ready%s%s\n",lens_ready?" dock":"",record_ready?" record":"");
    fflush(stdout);
}

static void music_erase(void){
#ifdef SLINT_GPU_DISC
    disc_stop();
#endif
    rec_clear();
    memset(&playing,0,sizeof playing);
}
static int ftick(int fd){
#ifdef SLINT_GPU_DISC
    if(disc.child>0 && disc.sock<0)disc_reap();
#endif
    Motion m;
    for(int i=0;i<96;i++){
        struct iovec io={&m,sizeof m};
        union { struct cmsghdr align; unsigned char bytes[CMSG_SPACE(2*sizeof(int))]; } ctrl;
        struct msghdr msg={.msg_iov=&io,.msg_iovlen=1,.msg_control=ctrl.bytes,.msg_controllen=sizeof ctrl.bytes};
        ssize_t n=recvmsg(fd,&msg,MSG_DONTWAIT|MSG_CMSG_CLOEXEC);
        if(n<0)break;
        int file=-1,valid=n==sizeof(m) && !(msg.msg_flags&(MSG_CTRUNC|MSG_TRUNC));
        for(struct cmsghdr *h=CMSG_FIRSTHDR(&msg);h;h=CMSG_NXTHDR(&msg,h)){
            if(h->cmsg_level!=SOL_SOCKET || h->cmsg_type!=SCM_RIGHTS)continue;
            int *files=(int *)CMSG_DATA(h);
            for(size_t j=0;j<(h->cmsg_len-CMSG_LEN(0))/sizeof(int);j++){
                if(file<0)file=files[j];else{valid=0;close(files[j]);}
            }
        }
        int rc=0;
        if(valid && m.op>=F_RECORD && m.op<=F_CLEAR)rc=music_packet(m,file);
#ifdef FX_BACKDROP
        else if(valid && m.op==18)backdrop_receive(file);
#endif
        else if(valid && file<0)rc=fpacket(m);
        if(file>=0)close(file);
        if(rc)return -1;
        if(!n)break;
        if(!valid)continue;
        // A cold switch or hold has already made a blocking atomic commit.
        // Poll for PAINT/cancel before spending another refresh on the intro.
        if(m.op>=F_HIDE && m.op<=F_SWITCH && fx.live)return 0;
    }
    if(!fx.kind)return 0;
    if(now()>fx.deadline)return ffinish(3);
    if(fx.preparing && !pthread_tryjoin_np(fx.worker,NULL)){
        fx.preparing=fx.opening=0;
        fx.painted=1;
        fx.prepared_layer=fx.kind==F_SWITCH;
        if(fx.kind==F_LAUNCH)fx.live_step=fx.frames+1;
        freply(2);
    }
    if(fx.kind==F_RECORD)return music_tick();
    if(fx.kind==F_DOCK){
        if(!fx.dirty)return 0;
        fx.dirty=0;
        dock_draw(&fx.buf[fx.side],!fx.drawn[fx.side],fx.m.dock,fx.m.flags);
        fx.drawn[fx.side]=1;
        if(fpresent()){
            lens_ready=0;
            printf("dock-off\n");fflush(stdout);
            return ffinish(2);
        }
        return 0;
    }
    if(fx.kind==F_LAUNCH){
        if(fx.frames>=LAUNCH_STEPS || (fx.opening && fx.frames>=LAUNCH_WAIT+3*fx.preparing))
            return ffinish(0);
        if(fx.hold && fx.opening && !fx.preparing && launch_changed()){
            if(pthread_create(&fx.worker,NULL,prepare_successor,NULL))return ffinish(0);
            fx.preparing=1;
        }
        Box b=fx.m.dst;
        fx.dst=launch_box(b,fx.m.dock,fx.frames+1);
        // Unsupported scaling drops only this optional feedback. Never
        // disable the proven drag/switch path or wait on a Python response.
        if(((!fx.frames || fx.frames+1==fx.live_step) && (fplane(fx.dst,1)||fplane(b,1)))||
           fpresent())return ffinish(2);
        return 0;
    }
    if(fx.kind==F_DRAG){
        if(!fx.dirty){fx.seq=0;return 0;}
        fx.dirty=0;
        fdraw(0);
    }else{
        if(!fx.painted){
            if(fx.opening && fx.intro<INTRO_STEPS && fopening())return ffinish(2);
            return 0;
        }
        // The pre-painted lead-in already contributes motion on a cold
        // minimize. Bound its total duration without shortening the fast path.
        int steps=fx.kind==F_SWITCH?8:fx.kind==F_RESTORE?18:20;
        if(fx.kind==F_HIDE && fx.intro)steps-=fx.intro>8?4:fx.intro/2;
        if(fx.frames>=steps)return ffinish(0);
        float t=(fx.frames+1.f)/(steps+1.f);
        fdraw(t);
    }
    if(fpresent()){
        fx.disabled=1;freply(0);return ffinish(2);
    }
    return 0;
}


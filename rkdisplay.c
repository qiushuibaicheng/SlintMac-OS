/* Direct scanout on the RK3528. No modeset, no EGL and no compositor.
 * All entry points are called on one playback thread with the desktop stopped. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include <xf86drm.h>
#include <xf86drmMode.h>
#include <drm_fourcc.h>
#include <libavutil/hwcontext_drm.h>
#include <libavutil/frame.h>
#include "rkdisplay.h"

enum { FB, X,Y,W,H, SX,SY,SW,SH, COLOR, CRTC, Z, ALPHA, KEY, N };
static const char *names[N]={"FB_ID","CRTC_X","CRTC_Y","CRTC_W","CRTC_H",
    "SRC_X","SRC_Y","SRC_W","SRC_H","COLOR_ENCODING","CRTC_ID","zpos","alpha","colorkey"};
struct layer {
    uint32_t id, prop[N], mask;
    uint64_t orig[N];
    int primary, nv12, argb, xrgb;
};
static int fd=-1, sliding, icon;
static struct layer base, spare, badge, shade;
static uint64_t live[N];
static uint32_t icons[4], black;
static AVFrame *held, *pending; /* retain both MPP buffers over the whole slide */
static int dim(int brightness);

static int inspect(drmModePlane *p, struct layer *a)
{
    a->id=p->plane_id;
    a->mask=p->possible_crtcs;
    for(unsigned i=0;i<p->count_formats;i++){
        a->nv12|=p->formats[i]==DRM_FORMAT_NV12;
        a->argb|=p->formats[i]==DRM_FORMAT_ARGB8888;
        a->xrgb|=p->formats[i]==DRM_FORMAT_XRGB8888;
    }
    drmModeObjectProperties *ps=drmModeObjectGetProperties(fd,a->id,DRM_MODE_OBJECT_PLANE);
    if(!ps)return -1;
    for(unsigned j=0;j<ps->count_props;j++){
        drmModePropertyPtr q=drmModeGetProperty(fd,ps->props[j]);
        if(!q)continue;
        if(!strcmp(q->name,"type"))a->primary=ps->prop_values[j]==DRM_PLANE_TYPE_PRIMARY;
        for(int i=0;i<N;i++)if(!strcmp(q->name,names[i])){
            if(!(q->flags&DRM_MODE_PROP_IMMUTABLE))a->prop[i]=q->prop_id;
            a->orig[i]=ps->prop_values[j];
        }
        drmModeFreeProperty(q);
    }
    drmModeFreeObjectProperties(ps);
    for(int i=0;i<COLOR;i++)if(!a->prop[i])return -1;
    return a->prop[CRTC]?0:-1;
}

static int panel(void)
{
    return base.orig[W]==2048 && base.orig[H]==1536;
}

static int supported_scanout(void)
{
#ifdef RKLINK
    /* The remote keyboard and pointer overlays have panel-specific geometry. */
    return panel();
#else
    /* fb0 can still be allocated at 2048x1536 after an HDMI change. Only
     * trust the primary plane's destination if it covers the active mode. */
    uint64_t w=base.orig[W],h=base.orig[H];
    if(!panel() && !(w==1360&&h==768) && !(w==1280&&h==720) && !(w==1920&&h==1080))
        return 0;
    drmModeCrtc *c=drmModeGetCrtc(fd,base.orig[CRTC]);
    if(!c)return 0;
    int ok=c->mode_valid && c->mode.hdisplay==w && c->mode.vdisplay==h &&
           !(c->mode.flags&DRM_MODE_FLAG_INTERLACE);
    drmModeFreeCrtc(c);
    return ok;
#endif
}

static int identify(void)
{
    drmModePlaneRes *list=drmModeGetPlaneResources(fd);
    if(!list)return -1;
    struct layer free_layers[16];
    unsigned count=0;
    int active=0;
    for(unsigned i=0;i<list->count_planes;i++){
        drmModePlane *p=drmModeGetPlane(fd,list->planes[i]);
        if(!p)continue;
        struct layer a={0};
        if(p->crtc_id||p->fb_id){
            active++;
            if(!inspect(p,&a)&&a.primary&&p->fb_id&&p->crtc_id)base=a;
        }else if(count<16&&!inspect(p,&a)&&!a.orig[FB]&&!a.orig[CRTC]){
            free_layers[count++]=a;
        }
        drmModeFreePlane(p);
    }
    drmModeFreePlaneResources(list);
    if(active!=1||!base.id||!base.orig[FB]||!base.orig[CRTC]||
       base.orig[X]||base.orig[Y]||!supported_scanout())return -1;

    drmModeRes *res=drmModeGetResources(fd);
    if(!res)return 0; /* Single-plane playback can still proceed. */
    unsigned mask=0;
    for(int i=0;i<res->count_crtcs&&i<32;i++)
        if(res->crtcs[i]==base.orig[CRTC])mask=1u<<i;
    drmModeFreeResources(res);

    /* Prefer Esmart2, which like the primary supports a colorkey. */
    for(unsigned i=0;i<count;i++){
        struct layer a=free_layers[i];
        if((a.mask&mask)&&a.nv12&&(!spare.id||a.prop[KEY]))spare=a;
    }
    for(unsigned i=0;i<count;i++){
        struct layer a=free_layers[i];
        if(!(a.mask&mask)||a.id==spare.id)continue;
        if(a.argb)badge=a;
        /* Same Cluster0 selection as rkstage. Esmart2 stays available for
         * the incoming NV12 video, or for an icon between transitions. */
        if((panel()?a.xrgb:a.argb)&&!a.prop[KEY]&&a.prop[ALPHA]&&a.prop[Z])shade=a;
    }
    if(!badge.id&&spare.argb)badge=spare;
    return 0;
}

int display_open(int brightness)
{
    if(fd>=0)return -1;
    fd=open("/dev/dri/card0",O_RDWR|O_CLOEXEC);
    if(fd<0)return -1;
    if(!drmIsMaster(fd)||drmSetClientCap(fd,DRM_CLIENT_CAP_ATOMIC,1)||identify()||
       !(held=av_frame_alloc())||!(pending=av_frame_alloc())){
        display_close();
        return -1;
    }
    if(brightness>=20&&brightness<100&&dim(brightness))
        fprintf(stderr,"KMS brightness overlay unavailable\n");
    return 0;
}

static int apply(drmModeAtomicReq *req, const struct layer *a, const uint64_t *v, int count)
{
    if(!v)return 0;
    for(int i=0;i<count;i++){
        if(a->prop[i]&&drmModeAtomicAddProperty(req,a->id,a->prop[i],v[i])<0)return -1;
    }
    return 0;
}

/* A test never submits a real frame. A real commit waits for the vblank,
 * which paces the transition and makes the previous framebuffer safe to free. */
static int commit_stack(const uint64_t *main, int count, const struct layer *extra,
                        const uint64_t *overlay, const uint64_t *top, int test)
{
    drmModeAtomicReq *req=drmModeAtomicAlloc();
    if(!req)return -1;
    int rc=-1;
    if(apply(req,&base,main,count)||apply(req,extra,overlay,N)||apply(req,&shade,top,N))
        goto done;
    /* With the shade at 3, keep z=2 available for the badge. A primary
     * moved from z>=2 to 1 still pairs with the incoming video at z=0. */
    if(top&&base.orig[Z]>1&&(!base.prop[Z]||
       drmModeAtomicAddProperty(req,base.id,base.prop[Z],top[FB]?1:base.orig[Z])<0))
        goto done;
    rc=drmModeAtomicCommit(fd,req,test?DRM_MODE_ATOMIC_TEST_ONLY:0,NULL);
done:
    drmModeAtomicFree(req);
    return rc;
}

static int commit(const uint64_t *main, int count, const struct layer *extra,
                  const uint64_t *overlay, int test)
{
    /* Leave the constant brightness plane out of all per-frame requests. */
    return commit_stack(main,count,extra,overlay,NULL,test);
}

static uint32_t import(const AVFrame *f)
{
    if(f->format!=AV_PIX_FMT_DRM_PRIME||!f->data[0]||!video_size_ok(f->width,f->height))return 0;
    const AVDRMFrameDescriptor *d=(const void*)f->data[0];
    const AVDRMObjectDescriptor *o=&d->objects[0];
    const AVDRMLayerDescriptor *l=&d->layers[0];
    if(d->nb_objects!=1||d->nb_layers!=1||o->fd<0||o->format_modifier||
       l->format!=DRM_FORMAT_NV12||l->nb_planes!=2)return 0;
    uint32_t hs[4]={0},ps[4]={0},off[4]={0},id=0;
    for(int i=0;i<2;i++){
        const AVDRMPlaneDescriptor *p=&l->planes[i];
        if(p->object_index || p->pitch<f->width || p->pitch>16384 ||
           p->offset<0 || p->offset>UINT32_MAX)return 0;
        ps[i]=p->pitch;off[i]=p->offset;
        uint64_t end=off[i]+(uint64_t)ps[i]*(f->height>>i);
        if(end>o->size)return 0;
    }
    if(drmPrimeFDToHandle(fd,o->fd,hs))return 0;
    hs[1]=hs[0];
    int rc=drmModeAddFB2(fd,f->width,f->height,DRM_FORMAT_NV12,hs,ps,off,&id,0);
    drmCloseBufferHandle(fd,hs[0]);
    return rc?0:id;
}


static int layout(const AVFrame *f, uint32_t fb, uint64_t v[N])
{
    unsigned w=f->width,h=f->height;
    AVRational sar=f->sample_aspect_ratio;
    double ratio=(double)w/h;
    if(sar.num>0&&sar.den>0)ratio*=av_q2d(sar);
    if(ratio>16 || ratio<0.1)return -1;
    v[FB]=fb;
    v[SW]=w<<16;v[SH]=h<<16;
    v[W]=base.orig[W];v[H]=base.orig[H];
    if(ratio>=(double)v[W]/v[H])v[H]=(unsigned)(v[W]/ratio+.5)&~1u;
    else v[W]=(unsigned)(v[H]*ratio+.5)&~1u;
    v[X]=(base.orig[W]-v[W])/2;v[Y]=(base.orig[H]-v[H])/2;
    v[COLOR]=f->colorspace==AVCOL_SPC_BT709 ||
             (f->colorspace==AVCOL_SPC_UNSPECIFIED && (w>=1280||h>=1280));
    return 0;
}

enum { STEPS=9, WEIGHT=STEPS*STEPS*STEPS };
static unsigned part(unsigned n, unsigned weight)
{
    return 2*((n*weight+WEIGHT)/(2*WEIGHT));
}

/* Crop the top layer from its top edge and the bottom layer from its
 * bottom edge. Keep all YUV source boundaries even, avoid negative CRTC
 * coordinates, and meet at exactly one seam even across aspect changes. */
static int compose(uint64_t old[N], uint64_t in[N], const uint64_t target[N],
                   int direction, int step)
{
    unsigned t=step*step*(3*STEPS-2*step); /* smoothstep in integer units */
    memcpy(old,live,sizeof(live));
    memcpy(in,target,sizeof(live));
    old[H]=part(live[H],WEIGHT-t);
    in[H]=part(target[H],t);
    old[SH]=(uint64_t)part(live[SH]>>16,WEIGHT-t)<<16;
    in[SH]=(uint64_t)part(target[SH]>>16,t)<<16;
    if(old[H]<4||in[H]<4||old[SH]<(4u<<16)||in[SH]<(4u<<16))return -1;
    uint64_t *top=direction>0?old:in,*bottom=direction>0?in:old;
    top[SY]=(direction>0?live[SH]:target[SH])-top[SH];
    top[Y]=(base.orig[H]-old[H]-in[H])/2;
    bottom[Y]=top[Y]+top[H];
    in[CRTC]=base.orig[CRTC];
    in[Z]=base.orig[Z]?0:1;
    in[ALPHA]=65535;
    return 0;
}

static int transition(const uint64_t target[N],int direction,int *steps)
{
    uint64_t old[STEPS][N],in[STEPS][N];
    /* Reject an impossible crop before changing the current picture. */
    for(int i=1;i<STEPS;i++){
        if(compose(old[i],in[i],target,direction,i)||
           commit(old[i],CRTC,&spare,in[i],1))return -1;
    }
    if(commit(target,CRTC,&spare,spare.orig,1))return -1;
    for(int i=1;i<STEPS;i++){
        if(commit(old[i],CRTC,&spare,in[i],0))return -1;
        sliding=1;
        *steps=i;
    }
    if(commit(target,CRTC,&spare,spare.orig,0))return -1;
    sliding=0;
    *steps=STEPS;
    return 0;
}

#ifdef RKLINK
#include "rklink_overlay.h"
#endif

static int submit(AVFrame *f,int direction,int *steps)
{
    if(fd<0||sliding||!f)return -1;
    uint32_t next=import(f);
    if(!next)return -1;
    uint64_t v[N]={0};
    if(layout(f,next,v))goto failed;
#ifdef RKLINK
    remote_fit(v,bar_rows);
    /* A remote picture, optional viewport and pending pointer/key overlays
     * share one atomic presentation. Normal media/slide code is unchanged. */
    if(!direction){
        if(remote_present(f,v)) goto failed;
        goto presented;
    }
#endif
    int resize=!live[FB]||memcmp(live+1,v+1,(CRTC-1)*sizeof(uint64_t));
    if(resize&&commit(v,CRTC,NULL,NULL,1))goto failed;
    if(direction&&live[FB]&&spare.id&&!icon&&!av_frame_ref(pending,f)){
        if(!transition(v,direction,steps))goto presented;
        if(sliding){
            /* A runtime error after successful test commits. Complete in one
             * operation, or roll both layers back to the last complete frame. */
            if(!commit(v,CRTC,&spare,spare.orig,0)){
                sliding=0;
                goto presented;
            }
            if(commit(live,CRTC,&spare,spare.orig,0)){
                /* Never remove a live FB or release its MPP buffer. */
                return -1;
            }
            sliding=0;
            goto failed;
        }
    }
#ifdef RKLINK
    if(remote_commit(v,resize?CRTC:1))goto failed;
#else
    if(commit(v,resize?CRTC:1,NULL,NULL,0))goto failed;
#endif
presented:
    av_frame_unref(pending);
    if(live[FB])drmModeRmFB(fd,live[FB]);
    memcpy(live,v,sizeof(live));
    av_frame_unref(held);
    av_frame_move_ref(held,f);
#ifdef CAPTURE
    extern int rkgrab(int,uint32_t,const char*);
    static int count;
    if(++count==35||count==87)rkgrab(fd,base.orig[CRTC],count==35?"first.raw":"next.raw");
#endif
    return 0;
failed:
    av_frame_unref(pending);
    drmModeRmFB(fd,next);
    return -1;
}

int display_frame(AVFrame *f)
{
    return submit(f,0,NULL);
}

int display_slide(AVFrame *f,int direction)
{
    int steps=0;
    display_hint(0);
    int rc=submit(f,direction,&steps);
    printf("slide steps=%d\n",steps);
    fflush(stdout);
    return rc;
}

/* These small, premultiplied ARGB icons are rendered once and reused. */
enum { SIZE=176 };
static int ink(int which,int x,int y)
{
    int ax=abs(x),ay=abs(y);
    if(which==1)return x>=-18&&x<=33&&ay*5<=3*(33-x);
    if(which==2){
        int dx=ax>14?ax-28:ax;
        return dx*dx+y*y<=7*7;
    }
    return (ay>=23&&ay<=29&&ax<=27)||(x*x+y*y<=8*8);
}

/* Zero creates the same full-size opaque black buffer as rkstage. */
static uint32_t make_overlay(int which)
{
    uint32_t w=which?SIZE:base.orig[W],h=which?SIZE:base.orig[H];
#ifdef RKLINK
    // Cluster0 must retain per-pixel alpha when only the video is present.
    uint32_t format=DRM_FORMAT_ARGB8888;
#else
    /* On TVs using Esmart0 + Cluster0, an XR24 shade can hide all video
     * despite the plane's global alpha. Keep the original panel path. */
    uint32_t format=which||!panel()?DRM_FORMAT_ARGB8888:DRM_FORMAT_XRGB8888;
#endif
    struct drm_mode_create_dumb bo={.width=w,.height=h,.bpp=32};
    if(drmIoctl(fd,DRM_IOCTL_MODE_CREATE_DUMB,&bo))return 0;
    struct drm_mode_map_dumb addr={.handle=bo.handle};
    uint32_t id=0;
    if(!drmIoctl(fd,DRM_IOCTL_MODE_MAP_DUMB,&addr)&&bo.pitch>=w*4&&
       bo.size>=(uint64_t)bo.pitch*h){
        void *ptr=mmap(NULL,bo.size,PROT_READ|PROT_WRITE,MAP_SHARED,fd,addr.offset);
        if(ptr!=MAP_FAILED){
            if(!which&&format==DRM_FORMAT_ARGB8888) {
                uint32_t *pixels=ptr;
                for(size_t i=0;i<bo.size/4;i++) pixels[i]=0xff000000;
            }
            else if(!which)memset(ptr,0,bo.size);
            else for(int j=0;j<SIZE;j++){
                uint32_t *row=(uint32_t*)((uint8_t*)ptr+j*bo.pitch);
                for(int i=0;i<SIZE;i++){
                    int x=i-SIZE/2,y=j-SIZE/2,r=x*x+y*y;
                    row[i]=r>80*80?0:r>78*78?0x80585858u:
                           ink(which,x,y)?0xffffffffu:0xab080b12u;
                }
            }
            munmap(ptr,bo.size);
            uint32_t hs[4]={bo.handle},ps[4]={bo.pitch},off[4]={0};
            if(drmModeAddFB2(fd,w,h,format,hs,ps,off,&id,0))id=0;
        }
    }
    struct drm_mode_destroy_dumb d={.handle=bo.handle};
    drmIoctl(fd,DRM_IOCTL_MODE_DESTROY_DUMB,&d);
    return id;
}

static int dim(int brightness)
{
    if(!shade.id)return -1;
    uint32_t fb=make_overlay(0);
    if(!fb)return -1;
    uint64_t v[N]={[FB]=fb,[CRTC]=base.orig[CRTC],
        [W]=base.orig[W],[H]=base.orig[H],
        [SW]=base.orig[W]<<16,[SH]=base.orig[H]<<16,
        [COLOR]=shade.orig[COLOR],[Z]=3,[ALPHA]=(100-brightness)*65535ULL*78/10000};
    if(commit_stack(NULL,0,NULL,NULL,v,1)||commit_stack(NULL,0,NULL,NULL,v,0)){
        drmModeRmFB(fd,fb);
        return -1;
    }
    black=fb;
    badge=spare.argb?spare:(struct layer){0};
    return 0;
}

void display_hint(int which)
{
    if(fd<0||!badge.id||sliding||which==icon||which<0||which>3)return;
    if(!which){
        if(!commit(NULL,0,&badge,badge.orig,0))icon=0;
        return;
    }
    if(!icons[which])icons[which]=make_overlay(which);
    if(!icons[which])return;
    uint64_t v[N]={[FB]=icons[which],[CRTC]=base.orig[CRTC],
        [X]=(base.orig[W]-SIZE)/2,[Y]=(base.orig[H]-SIZE)/2,
        [W]=SIZE,[H]=SIZE,[SW]=SIZE<<16,[SH]=SIZE<<16,
        [COLOR]=badge.orig[COLOR],[Z]=black?2:3,[ALPHA]=65535};
    if(!commit(NULL,0,&badge,v,1)&&!commit(NULL,0,&badge,v,0))icon=which;
}

#ifndef RKLINK
#include "rkprogress.h"
#endif

void display_close(void)
{
    if(fd<0)return;
#ifdef RKLINK
    remote_bar_close();
#endif
    /* Even a failure before the first video frame may leave a shade or
     * loading icon attached. Restore the entire composition in one vblank. */
    const struct layer *extra=sliding?&spare:icon?&badge:NULL;
    if(live[FB]||extra||black){
        int rc=commit_stack(live[FB]?base.orig:NULL,CRTC,extra,extra?extra->orig:NULL,
                            black?shade.orig:NULL,0);
        if(rc){
            /* Retry each plane independently. Leave any still-attached FB
             * to DRM fd cleanup rather than removing it from a live plane. */
            if(extra){
                if(commit(NULL,0,extra,extra->orig,0))perror("restore extra plane");
                else icon=sliding=0;
            }
            if(black){
                if(commit_stack(NULL,0,NULL,NULL,shade.orig,0))perror("restore brightness plane");
                else drmModeRmFB(fd,black);
            }
            if(live[FB]){
                if(commit(base.orig,CRTC,NULL,NULL,0))perror("restore primary plane");
                else drmModeRmFB(fd,live[FB]);
            }
        }else{
            icon=sliding=0;
            if(live[FB])drmModeRmFB(fd,live[FB]);
            if(black)drmModeRmFB(fd,black);
        }
    }
    for(int i=1;i<=3;i++)if(icons[i]&&icon!=i)drmModeRmFB(fd,icons[i]);
#ifndef RKLINK
    progress_free();
#endif
    close(fd);
    fd=-1;
    av_frame_free(&pending);
    av_frame_free(&held);
    base=spare=badge=shade=(struct layer){0};
    memset(live,0,sizeof live);
    memset(icons,0,sizeof icons);
    black=0;
    sliding=icon=0;
}

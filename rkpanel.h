/* Shared KMS ownership. Only the video backend may claim a free NV12 plane.
 * Keep fbcon's active scanout and mode. Release only the layers we acquired. */
#ifndef SLINT_RKPANEL_H
#define SLINT_RKPANEL_H
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/mman.h>
#include <sys/ioctl.h>
#ifdef WINDOW_FX
#include <pthread.h>
#include <sys/socket.h>
#endif
#include <xf86drm.h>
#include <xf86drmMode.h>
#include <drm_fourcc.h>
#include <sys/stat.h>

#ifdef TV_WALL
#ifdef WINDOW_FX
#error TV_WALL does not replace the UI framebuffer
#endif
static int W,H,shade_w,shade_h;
#else
#define W 2048
#define H 1536
#endif
#define KEY 0x80000000ULL
static int dev=-1;
static uint64_t screen_num,screen_den;
static uint32_t crtc,ui,video,shade,black;
static volatile sig_atomic_t stopping;
static void stop(int sig){(void)sig;stopping=1;}
static double now(void){
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts);
    return ts.tv_sec+ts.tv_nsec*1e-9;
}
struct property {uint32_t obj,id;char name[48];uint64_t orig;};
static struct property props[128];
static int nprops;
static struct property *prop(uint32_t obj,const char *name){
    for(int i=0;i<nprops;i++)
        if(props[i].obj==obj&&!strcmp(props[i].name,name))return &props[i];
    return NULL;
}
static int add(drmModeAtomicReq *r,uint32_t obj,const char *name,uint64_t val){
    struct property *p=prop(obj,name);
    if(!p||drmModeAtomicAddProperty(r,obj,p->id,val)<0){
        fprintf(stderr,"missing %u %s\n",obj,name);
        return -1;
    }
    return 0;
}
static int load_props(uint32_t id){
    drmModeObjectProperties *ps=drmModeObjectGetProperties(dev,id,DRM_MODE_OBJECT_PLANE);
    if(!ps)return -1;
    for(unsigned j=0;j<ps->count_props && nprops<128;j++){
        drmModePropertyPtr p=drmModeGetProperty(dev,ps->props[j]);
        if(!p)continue;
        struct property *q=&props[nprops++];
        q->id=p->prop_id;q->obj=id;q->orig=ps->prop_values[j];
        snprintf(q->name,sizeof(q->name),"%s",p->name);
        drmModeFreeProperty(p);
    }
    drmModeFreeObjectProperties(ps);
    return 0;
}
#ifdef TV_WALL
static int tv_mode(const drmModeModeInfo *m){
    int w=m->hdisplay,h=m->vdisplay;
    uint64_t num=(uint64_t)m->clock*1000,den=(uint64_t)m->htotal*m->vtotal;
    if(!((w==1360&&h==768)||(w==1280&&h==720)||(w==1920&&h==1080))||
       !den||num*2<119*den||num*2>121*den||
       (m->flags&(DRM_MODE_FLAG_INTERLACE|DRM_MODE_FLAG_DBLSCAN))||m->vscan>1)return 0;
    W=w;H=h;shade_w=W/2;shade_h=H/2;
    return 1;
}
static int tv_primary(void){
    const char *names[]={"CRTC_X","CRTC_Y","CRTC_W","CRTC_H"};
    uint64_t expected[]={0,0,W,H};
    for(unsigned i=0;i<4;i++){
        struct property *p=prop(ui,names[i]);
        if(!p||p->orig!=expected[i])return 0;
    }
    return prop(ui,"zpos")->orig<3;
}
#endif
static int identify(int want_video){
    dev=open("/dev/dri/card0",O_RDWR|O_CLOEXEC);
    if(dev<0||!drmIsMaster(dev)||drmSetClientCap(dev,DRM_CLIENT_CAP_ATOMIC,1))return -1;
    drmModeRes *res=drmModeGetResources(dev);
    if(!res)return -1;
    unsigned mask=0;
    for(int i=0;i<res->count_crtcs;i++){
        drmModeCrtc *c=drmModeGetCrtc(dev,res->crtcs[i]);
        if(!c)continue;
#ifdef TV_WALL
        if(c->mode_valid&&tv_mode(&c->mode)){
#else
        if(c->mode_valid&&c->mode.hdisplay==W&&c->mode.vdisplay==H){
#endif
            crtc=c->crtc_id; mask=1u<<i;
            screen_num=(uint64_t)c->mode.clock*1000;
            screen_den=(uint64_t)c->mode.htotal*c->mode.vtotal;
        }
        drmModeFreeCrtc(c);
    }
    drmModeFreeResources(res);
    if(!crtc||mask!=1||!screen_num||!screen_den)return -1;
    drmModePlaneRes *pr=drmModeGetPlaneResources(dev);
    if(!pr)return -1;
#ifdef TV_WALL
    int active=0;
#endif
    for(unsigned i=0;i<pr->count_planes;i++){
        drmModePlane *p=drmModeGetPlane(dev,pr->planes[i]);
#ifdef TV_WALL
        if(!p){drmModeFreePlaneResources(pr);return -1;}
        if(p->crtc_id||p->fb_id)active++;
#endif
        if(!p)continue;
        uint32_t id=p->plane_id;
        if((p->possible_crtcs&mask) && !load_props(id)){
            struct property *kind=prop(id,"type");
            if(kind&&kind->orig==DRM_PLANE_TYPE_PRIMARY && p->crtc_id==crtc &&
               p->fb_id&&prop(id,"colorkey")&&!prop(id,"colorkey")->orig)ui=id;
            else if(!p->crtc_id && !p->fb_id){
                if(prop(id,"colorkey")){if(want_video)video=id;}
                else shade=id;
            }
        }
        drmModeFreePlane(p);
    }
    drmModeFreePlaneResources(pr);
    if(!ui||(want_video&&!video)||!shade||!prop(ui,"zpos"))return -1;
#ifdef TV_WALL
    if(active!=1||!tv_primary())return -1;
#endif
    return 0;
}
#ifndef TV_WALL
static int shade_w=W/2,shade_h=H/2;
#endif
static int shown_light=100;
static int black_buffer(void){
    struct drm_mode_create_dumb alloc={.width=shade_w,.height=shade_h,.bpp=32};
    if(ioctl(dev,DRM_IOCTL_MODE_CREATE_DUMB,&alloc))return -1;
    struct drm_mode_map_dumb addr={.handle=alloc.handle};
    if(ioctl(dev,DRM_IOCTL_MODE_MAP_DUMB,&addr))return -1;
    void *mem=mmap(0,alloc.size,PROT_READ|PROT_WRITE,MAP_SHARED,dev,addr.offset);
    if(mem==MAP_FAILED)return -1;
#if defined(FX_BACKDROP) || defined(TV_WALL)
    // RK3528: with just Esmart0 + Cluster0 the XRGB black plane completely
    // occludes fb0 even at partial global alpha. Use the ARGB blend path.
    // Initialize once, keep dim() as a property-only change on every slider step.
    const uint32_t format=DRM_FORMAT_ARGB8888;
    uint32_t *pixels=mem;
    for(size_t i=0;i<alloc.size/sizeof(*pixels);i++)pixels[i]=0xff000000u;
#else
    const uint32_t format=DRM_FORMAT_XRGB8888;
    memset(mem,0,alloc.size);
#endif
    munmap(mem,alloc.size);
    uint32_t hs[4]={alloc.handle},ps[4]={alloc.pitch},off[4]={0};
    return drmModeAddFB2(dev,shade_w,shade_h,format,hs,ps,off,&black,0);
}
static int place(drmModeAtomicReq *r,uint32_t plane,uint32_t fb,int w,int h,int z){
    int y=0;
#ifdef TV_WALL
    if(plane==video){
        /* The packaged 4:3 source is wider than tall but narrower than all
         * supported TVs. Crop vertically with even NV12 chroma coordinates. */
        int crop=((w*H+W)/W)&~1;
        if(crop>h||crop<2)return -1;
        y=((h-crop)/2)&~1;
        h=crop;
    }
#endif
    return add(r,plane,"CRTC_ID",crtc)||add(r,plane,"FB_ID",fb)||
        add(r,plane,"CRTC_X",0)||add(r,plane,"CRTC_Y",0)||
        add(r,plane,"CRTC_W",W)||add(r,plane,"CRTC_H",H)||
        add(r,plane,"SRC_X",0)||add(r,plane,"SRC_Y",y<<16)||
        add(r,plane,"SRC_W",w<<16)||add(r,plane,"SRC_H",h<<16)||add(r,plane,"zpos",z);
}
static int dim(drmModeAtomicReq *r,int brightness){
    if(brightness<20)brightness=20;
    if(brightness>100)brightness=100;
    return add(r,shade,"alpha",(100-brightness)*65535ULL*78/10000);
}
static int restore(void){
    drmModeAtomicReq *r=drmModeAtomicAlloc();
    if(!r)return -1;
    int fail=0;
    for(int i=0;i<nprops;i++){
        struct property *p=props+i;
#ifdef TV_WALL
        /* The wallpaper never owns the UI framebuffer or geometry. */
        if((p->obj==ui&&(!strcmp(p->name,"colorkey")||
            (!strcmp(p->name,"zpos")&&!p->orig)))||
#else
        if((p->obj==ui&&(!strcmp(p->name,"colorkey")||!strcmp(p->name,"FB_ID")||
            (!strcmp(p->name,"zpos")&&!p->orig)||
            !strncmp(p->name,"SRC_",4)||!strncmp(p->name,"CRTC_",5)))||
#endif
           ((p->obj==video||p->obj==shade)&&(!strcmp(p->name,"FB_ID")||
             !strcmp(p->name,"CRTC_ID")||!strcmp(p->name,"zpos")||
             !strcmp(p->name,"COLOR_ENCODING")||!strcmp(p->name,"alpha"))))
            fail|=add(r,p->obj,p->name,p->orig);
    }
    int rc=fail? -1:drmModeAtomicCommit(dev,r,0,NULL);
    drmModeAtomicFree(r);
    if(rc)perror("layer reset");
    return rc;
}
#endif

/* Browser fullscreen scanout on RK3528. Only the presentation thread owns
 * this fd. No modeset, change to fbdev's primary, or mapping of video data. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <xf86drm.h>
#include <xf86drmMode.h>
#include <drm_fourcc.h>
#include "webplane.h"

enum { FB, CRTC, X,Y,W,H, SX,SY,SW,SH, Z,ALPHA,COLOR, KEY,TYPE, N };
static const char *const names[N]={
    "FB_ID","CRTC_ID","CRTC_X","CRTC_Y","CRTC_W","CRTC_H",
    "SRC_X","SRC_Y","SRC_W","SRC_H","zpos","alpha","COLOR_ENCODING","colorkey","type"
};
struct Layer {
    uint32_t id,prop[N];
    uint64_t orig[N];
    unsigned immutable,esmart2;
};
enum { TILE=64, ARROW=32 };
struct Surface {
    uint32_t fb,pitch;
    size_t size;
    uint8_t *map;
    int left,top;
};
struct Pointer {
    struct Surface buf[2],*live;
    int ready,w,h,scale,x,y,shown_x,shown_y;
    uint32_t background,sprite[ARROW][ARROW];
};
struct WebPlane {
    int fd,brightness;
    unsigned index;
    uint32_t crtc,w,h,video_z,black,front;
    struct Layer video,shade;
    struct Pointer pointer;
    SlintCodecMsg layout;
    uint64_t seq,ns;
};

static int tv_mode(const drmModeModeInfo *m)
{
    uint32_t w=m->hdisplay,h=m->vdisplay;
    uint64_t hz=(uint64_t)m->clock*1000,total=(uint64_t)m->htotal*m->vtotal;
    return ((w==1360&&h==768)||(w==1280&&h==720)||(w==1920&&h==1080)) &&
           total && hz*2>=119*total && hz*2<=121*total && m->vscan<=1 &&
           !(m->flags&(DRM_MODE_FLAG_INTERLACE|DRM_MODE_FLAG_DBLSCAN));
}

/* Read the existing route without forcing an HDMI reprobe. A connected
 * second output sharing the same CRTC is also an unsupported configuration. */
static int find_tv(struct WebPlane *s)
{
    drmModeRes *r=drmModeGetResources(s->fd);
    if(!r)return -1;
    int hdmi=0,ok=0;
    for(int i=0;i<r->count_crtcs;i++){
        drmModeCrtc *c=drmModeGetCrtc(s->fd,r->crtcs[i]);
        if(!c)goto done;
        if(c->mode_valid){
            if(s->crtc || i>=32 || !tv_mode(&c->mode)){
                drmModeFreeCrtc(c);
                goto done;
            }
            s->index=i;s->crtc=c->crtc_id;
            s->w=c->mode.hdisplay;s->h=c->mode.vdisplay;
        }
        drmModeFreeCrtc(c);
    }
    if(!s->crtc)goto done;
    for(int i=0;i<r->count_connectors;i++){
        drmModeConnector *c=drmModeGetConnectorCurrent(s->fd,r->connectors[i]);
        if(!c)goto done;
        if(c->encoder_id){
            drmModeEncoder *e=drmModeGetEncoder(s->fd,c->encoder_id);
            if(!e){drmModeFreeConnector(c);goto done;}
            if(e->crtc_id){
                int valid=e->crtc_id==s->crtc && c->connection==DRM_MODE_CONNECTED &&
                          c->connector_type==DRM_MODE_CONNECTOR_HDMIA;
                if(!valid){drmModeFreeEncoder(e);drmModeFreeConnector(c);goto done;}
                hdmi++;
            }
            drmModeFreeEncoder(e);
        }
        drmModeFreeConnector(c);
    }
    ok=hdmi==1;
done:
    drmModeFreeResources(r);
    if(!ok)errno=ENODEV;
    return ok?0:-1;
}

static int inspect(int fd,uint32_t id,struct Layer *a)
{
    drmModeObjectProperties *ps=drmModeObjectGetProperties(fd,id,DRM_MODE_OBJECT_PLANE);
    if(!ps)return -1;
    a->id=id;
    for(unsigned i=0;i<ps->count_props;i++){
        drmModePropertyRes *p=drmModeGetProperty(fd,ps->props[i]);
        if(!p){drmModeFreeObjectProperties(ps);return -1;}
        if(!strcmp(p->name,"NAME") && (p->flags&DRM_MODE_PROP_BITMASK)){
            for(int k=0;k<p->count_enums;k++)
                if(!strcmp(p->enums[k].name,"Esmart2-win0") && p->enums[k].value<64 &&
                   (ps->prop_values[i] & (1ULL<<p->enums[k].value)))a->esmart2=1;
        }
        for(int j=0;j<N;j++)if(!strcmp(p->name,names[j])){
            a->prop[j]=p->prop_id;
            a->orig[j]=ps->prop_values[i];
            if(p->flags&DRM_MODE_PROP_IMMUTABLE)a->immutable|=1u<<j;
            break;
        }
        drmModeFreeProperty(p);
    }
    drmModeFreeObjectProperties(ps);
    for(int i=0;i<=Z;i++)if(!a->prop[i])return -1;
    return a->prop[TYPE]?0:-1;
}

static int primary_ok(struct WebPlane *s,const struct Layer *p)
{
    if(p->orig[TYPE]!=DRM_PLANE_TYPE_PRIMARY || !p->orig[FB] ||
       p->orig[CRTC]!=s->crtc || p->orig[X] || p->orig[Y] ||
       p->orig[W]!=s->w || p->orig[H]!=s->h || p->orig[KEY])return 0;
    /* The virtual fb may still be 2048x1536. Check its actual format, not
     * a list of supported formats. GETFB2 returns fresh GEM handles. */
    drmModeFB2 *fb=drmModeGetFB2(s->fd,p->orig[FB]);
    if(!fb)return 0;
    int ok=fb->pixel_format==DRM_FORMAT_XRGB8888;
    for(int i=0;i<4;i++){
        int j=0;
        while(j<i && fb->handles[j]!=fb->handles[i])j++;
        if(j==i && fb->handles[i])drmCloseBufferHandle(s->fd,fb->handles[i]);
    }
    drmModeFreeFB2(fb);
    return ok;
}

static int choose_layers(struct WebPlane *s)
{
    drmModePlaneRes *list=drmModeGetPlaneResources(s->fd);
    if(!list)return -1;
    int primary=0,ok=0;
    for(unsigned i=0;i<list->count_planes;i++){
        drmModePlane *p=drmModeGetPlane(s->fd,list->planes[i]);
        if(!p)goto done;
        struct Layer a={0};
        int active=p->fb_id || p->crtc_id;
        int usable=(p->possible_crtcs&(1u<<s->index)) && !inspect(s->fd,p->plane_id,&a);
        int nv12=0,argb=0;
        for(unsigned j=0;j<p->count_formats;j++){
            nv12|=p->formats[j]==DRM_FORMAT_NV12;
            argb|=p->formats[j]==DRM_FORMAT_ARGB8888;
        }
        drmModeFreePlane(p);
        if(active){
            if(primary || !usable || !primary_ok(s,&a) || a.orig[Z]>=3)goto done;
            primary=1;
            s->video_z=a.orig[Z]<2?2:3;
        }else if(usable && !a.orig[FB] && !a.orig[CRTC] && !a.orig[KEY] &&
                 a.orig[TYPE]!=DRM_PLANE_TYPE_PRIMARY){
            /* This BSP advertises its full Esmart2 scaler as a cursor.
             * The TV fbdev session uses a software pointer. Match the
             * actual immutable VOP name, not an arbitrary cursor plane. */
            if(nv12 && a.esmart2 && a.prop[KEY])s->video=a;
            else if(a.orig[TYPE]==DRM_PLANE_TYPE_OVERLAY && argb &&
                    !a.prop[KEY] && a.prop[ALPHA])s->shade=a;
        }
    }
    ok=primary && s->video.id && (s->brightness==100 || (s->shade.id && s->video_z<3));
done:
    drmModeFreePlaneResources(list);
    if(!ok)errno=ENOTSUP;
    return ok?0:-1;
}

/* The fd has exclusive DRM master, but fbdev hotplug can still reset the
 * scanout. Never put our old layout back over a different active plane. */
static int still_owned(struct WebPlane *s,const struct Layer *a,uint32_t expected)
{
    struct drm_mode_get_plane p={.plane_id=a->id};
    if(drmIoctl(s->fd,DRM_IOCTL_MODE_GETPLANE,&p))return 0;
    if(p.fb_id==expected && p.crtc_id==(expected?s->crtc:0))return 1;
    errno=EBUSY;
    return 0;
}

static int scanout_ok(struct WebPlane *s)
{
    drmModeCrtc *c=drmModeGetCrtc(s->fd,s->crtc);
    if(!c)return 0;
    int ok=c->mode_valid && tv_mode(&c->mode) &&
           c->mode.hdisplay==s->w && c->mode.vdisplay==s->h;
    drmModeFreeCrtc(c);
    if(!ok){errno=ENODEV;return 0;}
    uint32_t top=s->pointer.live?s->pointer.live->fb:s->black;
    return still_owned(s,&s->video,s->front) &&
           (!top || still_owned(s,&s->shade,top));
}

/* RMFB and the mapping retain their own references after DESTROY_DUMB.
 * The original dimmer is immutable and needs no persistent mapping. */
static uint32_t make_argb(struct WebPlane *s,uint32_t w,uint32_t h,
                          uint32_t fill,struct Surface *surface)
{
    struct drm_mode_create_dumb bo={.width=w,.height=h,.bpp=32};
    if(drmIoctl(s->fd,DRM_IOCTL_MODE_CREATE_DUMB,&bo))return 0;
    struct drm_mode_map_dumb addr={.handle=bo.handle};
    uint32_t fb=0;
    if(!drmIoctl(s->fd,DRM_IOCTL_MODE_MAP_DUMB,&addr) && bo.pitch>=w*4 &&
       bo.size>=(uint64_t)h*bo.pitch){
        uint32_t *pixels=mmap(NULL,bo.size,PROT_READ|PROT_WRITE,MAP_SHARED,s->fd,addr.offset);
        if(pixels!=MAP_FAILED){
            for(size_t i=0;i<bo.size/4;i++)pixels[i]=fill;
            uint32_t handles[4]={bo.handle},strides[4]={bo.pitch},offsets[4]={0};
            if(drmModeAddFB2(s->fd,w,h,DRM_FORMAT_ARGB8888,
                             handles,strides,offsets,&fb,0))fb=0;
            if(fb && surface)
                *surface=(struct Surface){.fb=fb,.pitch=bo.pitch,.size=bo.size,
                                          .map=(uint8_t *)pixels,.left=-1};
            else munmap(pixels,bo.size);
        }
    }
    struct drm_mode_destroy_dumb d={.handle=bo.handle};
    drmIoctl(s->fd,DRM_IOCTL_MODE_DESTROY_DUMB,&d);
    return fb;
}

static int enable_dim(struct WebPlane *s);
static void prepare_pointer(struct WebPlane *s);

struct WebPlane *webplane_open(int brightness)
{
    struct WebPlane *s=calloc(1,sizeof *s);
    if(!s)return NULL;
    s->brightness=brightness<20?20:brightness>100?100:brightness;
    s->fd=open("/dev/dri/card0",O_RDWR|O_CLOEXEC);
    if(s->fd>=0 && !drmIsMaster(s->fd)){
        errno=EBUSY;
        webplane_close(s);
        return NULL;
    }
    if(s->fd<0 || drmSetClientCap(s->fd,DRM_CLIENT_CAP_ATOMIC,1) ||
       find_tv(s) || choose_layers(s) || (s->brightness<100 && enable_dim(s))){
        webplane_close(s);
        return NULL;
    }
    prepare_pointer(s);
    return s;
}

void webplane_child_detach(struct WebPlane *s)
{
    if(!s || s->fd<0)return;
    int saved=errno;
    for(int i=0;i<2;i++){
        struct Surface *b=&s->pointer.buf[i];
        if(b->map)munmap(b->map,b->size);
    }
    close(s->fd);
    s->fd=-1;
    errno=saved;
}

static uint32_t import_video(int card,int fd,const SlintCodecMsg *m)
{
    struct stat st;
    uint32_t w=m->width,h=m->height;
    if(fstat(fd,&st))return 0;
    if(w<32 || h<32 || w>2560 || h>2560 || ((w|h)&1) || w*h>2560*1440 ||
       !m->size || m->size>SC_MAX_FRAME || (st.st_size>0 && st.st_size<m->size)){
        errno=EINVAL;
        return 0;
    }
    uint32_t handles[4]={0},strides[4]={0},offsets[4]={0},fb=0;
    for(int i=0;i<2;i++){
        strides[i]=m->stride[i];offsets[i]=m->offset[i];
        if(strides[i]<w || strides[i]>16384 ||
           (uint64_t)offsets[i]+(uint64_t)((h>>i)-1)*strides[i]+w>m->size){
            errno=EINVAL;
            return 0;
        }
    }
    if(drmPrimeFDToHandle(card,fd,handles))return 0;
    handles[1]=handles[0];
    int rc=drmModeAddFB2(card,w,h,DRM_FORMAT_NV12,handles,strides,offsets,&fb,0);
    drmCloseBufferHandle(card,handles[0]);
    return rc?0:fb;
}

static int attach(drmModeAtomicReq *r,const struct Layer *a,const uint64_t *v,int last)
{
    for(int j=0;j<=last;j++){
        if(!a->prop[j])continue;
        if(a->immutable&(1u<<j)){
            if(v[j]!=a->orig[j]){errno=ENOTSUP;return -1;}
        }else if(drmModeAtomicAddProperty(r,a->id,a->prop[j],v[j])<0)return -1;
    }
    return 0;
}

static int add_dim(struct WebPlane *s,drmModeAtomicReq *r,uint32_t fb)
{
    if(!fb)return attach(r,&s->shade,s->shade.orig,ALPHA);
    uint64_t dim[N]={[FB]=fb,[CRTC]=s->crtc,[W]=s->w,[H]=s->h,
        [SW]=s->w<<16,[SH]=s->h<<16,[Z]=3,
        [ALPHA]=(100-s->brightness)*65535ULL*78/10000};
    return attach(r,&s->shade,dim,ALPHA);
}

/* Opaque AR24 pixels and global alpha when the pointer is absent. */
static int enable_dim(struct WebPlane *s)
{
    uint32_t fb=make_argb(s,s->w,s->h,0xff000000,NULL);
    if(!fb)return -1;
    drmModeAtomicReq *r=drmModeAtomicAlloc();
    if(r && scanout_ok(s) && still_owned(s,&s->shade,0) && !add_dim(s,r,fb) &&
       !drmModeAtomicCommit(s->fd,r,DRM_MODE_ATOMIC_TEST_ONLY,NULL) &&
       !drmModeAtomicCommit(s->fd,r,0,NULL))s->black=fb;
    if(r)drmModeAtomicFree(r);
    if(s->black)return 0;
    int saved=errno;
    drmModeRmFB(s->fd,fb);
    errno=saved;
    return -1;
}

int webplane_pointer_ready(struct WebPlane *s)
{
    return s && s->fd>=0 && s->pointer.ready;
}

void webplane_pointer(struct WebPlane *s,int x,int y)
{
    if(!webplane_pointer_ready(s))return;
    struct Pointer *p=&s->pointer;
    if(x<0 || y<0){p->x=p->y=-1;return;}
    p->x=x<(int)s->w?x:(int)s->w-1;
    p->y=y<(int)s->h?y:(int)s->h-1;
}

static void release_pointer(struct WebPlane *s)
{
    struct Pointer *p=&s->pointer;
    p->ready=0;
    for(int i=0;i<2;i++){
        struct Surface *b=&p->buf[i];
        if(b->map)munmap(b->map,b->size);
        if(b->fb)drmModeRmFB(s->fd,b->fb);
        *b=(struct Surface){0};
    }
    p->live=NULL;
}

/* Coverage at four samples per axis. The sprite is premultiplied over the
 * translucent black dimmer, so moving it never requires reading VRAM. */
static int inside(const int points[7][2],int x,int y)
{
    int hit=0;
    for(int i=0,j=6;i<7;j=i++){
        int x0=points[i][0]*8,y0=points[i][1]*8;
        int x1=points[j][0]*8,y1=points[j][1]*8;
        if((y0>y)!=(y1>y) && x<x0+(y-y0)*(x1-x0)/(y1-y0))hit=!hit;
    }
    return hit;
}

static void make_arrow(struct Pointer *p)
{
    static const int outer[7][2]={{0,0},{0,28},{8,21},{13,32},{20,29},{14,18},{26,18}};
    static const int inner[7][2]={{2,4},{2,23},{8,18},{14,29},{17,28},{11,16},{20,16}};
    int side=ARROW/p->scale;
    unsigned dim=p->background>>24;
    for(int y=0;y<side;y++)for(int x=0;x<side;x++){
        unsigned a=0,gray=0;
        for(int j=1;j<8;j+=2)for(int i=1;i<8;i+=2){
            int sx=(x*8+i)*p->scale,sy=(y*8+j)*p->scale;
            if(!inside(outer,sx,sy)){a+=dim;continue;}
            a+=255;
            if(inside(inner,sx,sy))gray+=255-dim;
        }
        p->sprite[y][x]=((a/16)<<24)|(gray/16)*0x10101u;
    }
}

static int add_pointer(struct WebPlane *s,drmModeAtomicReq *r,struct Surface *b,int x,int y)
{
    struct Pointer *p=&s->pointer;
    uint64_t layer[N]={[FB]=b->fb,[CRTC]=s->crtc,[Z]=3,[ALPHA]=65535,
        [X]=x,[Y]=y,[W]=p->w*p->scale,[H]=p->h*p->scale,
        [SW]=(uint64_t)p->w<<16,[SH]=(uint64_t)p->h<<16};
    return attach(r,&s->shade,layer,ALPHA);
}

static void prepare_pointer(struct WebPlane *s)
{
    if(!s->shade.id || s->video_z>=3 || !still_owned(s,&s->shade,s->black))return;
    struct Pointer *p=&s->pointer;
    /* At 100% brightness move a small tile. With a dimmer the same plane
     * needs full coverage. Scale a half-size AR24 surface in the VOP. */
    p->scale=s->black?2:1;
    p->w=s->black?s->w/2:TILE;
    p->h=s->black?s->h/2:TILE;
    p->background=(uint32_t)((100-s->brightness)*65535*78/10000>>8)<<24;
    p->x=p->y=-1;
    for(int i=0;i<2;i++){
        struct Surface *b=&p->buf[i];
        if(!make_argb(s,p->w,p->h,p->background,b))goto fail;
        drmModeAtomicReq *r=drmModeAtomicAlloc();
        if(!r)goto fail;
        int x=i && !s->black?s->w-TILE:0,y=i && !s->black?s->h-TILE:0;
        int rc=add_pointer(s,r,b,x,y) ||
               drmModeAtomicCommit(s->fd,r,DRM_MODE_ATOMIC_TEST_ONLY,NULL);
        drmModeAtomicFree(r);
        if(rc)goto fail;
    }
    make_arrow(p);
    p->ready=1;
    return;
fail:
    release_pointer(s);
}

/* Keep even the small tile entirely on-screen, independently of the
 * hotspot. Mirror the arrow near an edge to keep its tip at the target. */
static int draw_pointer(struct WebPlane *s,drmModeAtomicReq *r,struct Surface *b)
{
    struct Pointer *p=&s->pointer;
    int ox=0,oy=0,side=ARROW/p->scale;
    if(!s->black){
        ox=p->x&~1;oy=p->y&~1;
        if(ox>(int)s->w-TILE)ox=s->w-TILE;
        if(oy>(int)s->h-TILE)oy=s->h-TILE;
    }
    int x=(p->x-ox)/p->scale,y=(p->y-oy)/p->scale;
    int flip_x=x+side>p->w,flip_y=y+side>p->h;
    if(b->left>=0)for(int j=0;j<side;j++){
        uint32_t *row=(uint32_t *)(b->map+(size_t)(b->top+j)*b->pitch)+b->left;
        for(int i=0;i<side;i++)row[i]=p->background;
    }
    b->left=flip_x?x-side+1:x;
    b->top=flip_y?y-side+1:y;
    for(int j=0;j<side;j++){
        uint32_t *row=(uint32_t *)(b->map+(size_t)(b->top+j)*b->pitch)+b->left;
        const uint32_t *src=p->sprite[flip_y?side-1-j:j];
        if(flip_x)for(int i=0;i<side;i++)row[i]=src[side-1-i];
        else memcpy(row,src,(size_t)side*4);
    }
    return add_pointer(s,r,b,ox,oy);
}

static void geometry(const struct WebPlane *s,const SlintCodecMsg *m,uint64_t *v)
{
    unsigned w=m->width,h=m->height,dw=s->w,dh=s->h,x=0,y=0;
    if(w*9==h*16 && w*dh>h*dw){
        /* 1360x768 is slightly narrower than 16:9. Trim just the two
         * edges, keeping the NV12 source origin on a chroma pair. */
        unsigned crop=((h*dw+dh)/dh)&~1u;
        x=((w-crop)/2)&~1u;
        w=crop;
    }else if(w*dh>h*dw)dh=((dw*h+w/2)/w)&~1u;
    else if(w*dh<h*dw)dw=((dh*w+h/2)/h)&~1u;
    v[X]=(s->w-dw)/2;v[Y]=(s->h-dh)/2;
    v[W]=dw;v[H]=dh;
    v[SX]=x<<16;v[SY]=y<<16;v[SW]=w<<16;v[SH]=h<<16;
}

static void sample(struct WebPlane *s)
{
    if(!drmCrtcGetSequence(s->fd,s->crtc,&s->seq,&s->ns) && s->ns)return;
    s->ns=0;
    if(s->index==0){
        drmVBlank v={.request={.type=DRM_VBLANK_RELATIVE,.sequence=0}};
        if(!drmWaitVBlank(s->fd,&v)){
            s->seq=v.reply.sequence;
            s->ns=(uint64_t)v.reply.tval_sec*1000000000+v.reply.tval_usec*1000;
        }
    }
}

int webplane_stamp(struct WebPlane *s,uint64_t *seq,uint64_t *ns)
{
    if(!s || !s->ns || !seq || !ns)return -1;
    *seq=s->seq;*ns=s->ns;
    return 0;
}

static int flip(struct WebPlane *s,uint32_t fb,const SlintCodecMsg *m,
                int move,struct Surface *next)
{
    int rc=-1;
    drmModeAtomicReq *r=drmModeAtomicAlloc();
    if(!r)return -1;
    const SlintCodecMsg *prev=&s->layout;
    int changed=!s->front || m->width!=prev->width || m->height!=prev->height ||
                memcmp(m->stride,prev->stride,sizeof m->stride) ||
                memcmp(m->offset,prev->offset,sizeof m->offset);
    uint64_t v[N]={[FB]=fb,[CRTC]=s->crtc,[Z]=s->video_z,[ALPHA]=65535,
                   [COLOR]=(m->width>=1280 || m->height>576)};
    if(changed)geometry(s,m,v);
    if(attach(r,&s->video,v,changed?COLOR:FB))goto done;
    if(move){
        if(next?draw_pointer(s,r,next):add_dim(s,r,s->black))goto done;
        /* Positions stay inside the CRTC. A move reuses the tested mode
         * and layout. A real flip failure still retries without the tile. */
        changed|=!s->pointer.live || !next;
    }
    if(changed && drmModeAtomicCommit(s->fd,r,DRM_MODE_ATOMIC_TEST_ONLY,NULL))goto done;
    rc=drmModeAtomicCommit(s->fd,r,0,NULL);
done:
    drmModeAtomicFree(r);
    return rc;
}

int webplane_show(struct WebPlane *s,int fd,const SlintCodecMsg *m)
{
    if(!s || !m || fd<0){errno=EINVAL;return -1;}
    if(!scanout_ok(s))return -1;
    uint32_t fb=import_video(s->fd,fd,m);
    if(!fb)return -1;
    struct Pointer *p=&s->pointer;
    if(p->ready && p->x>=0 && !p->live && !s->black && !still_owned(s,&s->shade,0))
        release_pointer(s);
    int show=p->ready && p->x>=0;
    int move=show?(!p->live || p->shown_x!=p->x || p->shown_y!=p->y):p->live!=NULL;
    struct Surface *next=show?p->live:NULL;
    if(show && move)next=&p->buf[p->live==&p->buf[0]];
    int rc=flip(s,fb,m,move,next);
    if(rc && (show || p->live)){
        /* An unsupported position or plane combination must not cost a
         * video frame. Retry the very same FB with the normal dimmer. */
        p->ready=0;
        next=NULL;
        if(scanout_ok(s))rc=flip(s,fb,m,p->live!=NULL,NULL);
    }
    if(rc){
        int saved=errno;
        drmModeRmFB(s->fd,fb);
        errno=saved;
        return -1;
    }
    /* One blocking vblank for both layers. Only now reuse the old side. */
    sample(s);
    p->live=next;p->shown_x=p->x;p->shown_y=p->y;
    if(!p->ready && p->buf[0].fb)release_pointer(s);
    if(s->front)drmModeRmFB(s->fd,s->front);
    s->front=fb;s->layout=*m;
    return 0;
}

static int restore(struct WebPlane *s,int dim)
{
    if(!scanout_ok(s))return -1;
    drmModeAtomicReq *r=drmModeAtomicAlloc();
    if(!r)return -1;
    int rc=-1;
    int reset_top=s->pointer.live || (dim && s->black);
    if((!s->front || !attach(r,&s->video,s->video.orig,COLOR)) &&
       (!reset_top || !add_dim(s,r,dim?0:s->black)))
        rc=drmModeAtomicCommit(s->fd,r,0,NULL);
    drmModeAtomicFree(r);
    return rc;
}

int webplane_hide(struct WebPlane *s)
{
    if(!s || s->fd<0){errno=EINVAL;return -1;}
    webplane_pointer(s,-1,-1);
    if(!s->front)return 0;
    if(restore(s,0))return -1;
    s->pointer.live=NULL;
    uint32_t fb=s->front;
    s->front=0;
    s->seq=s->ns=0;
    return drmModeRmFB(s->fd,fb)?-1:0;
}

void webplane_close(struct WebPlane *s)
{
    if(!s)return;
    int saved=errno;
    if(s->fd>=0){
        if(s->front || s->black)restore(s,1);
        /* RMFB also detaches our own overlays if the full restore failed. */
        if(s->front)drmModeRmFB(s->fd,s->front);
        release_pointer(s);
        if(s->black)drmModeRmFB(s->fd,s->black);
        close(s->fd);
    }
    free(s);
    errno=saved;
}

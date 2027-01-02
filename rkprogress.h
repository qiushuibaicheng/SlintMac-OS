/* Optional ARGB seek controls. Reuse the hint plane, never touch a video
 * buffer. Only attaching and detaching the strip need a KMS commit. */
#pragma once
#if __has_include(<cairo/cairo.h>)
#include <cairo/cairo.h>
#else
/* The CD1000 image has the Cairo runtime without the development package. */
typedef struct _cairo cairo_t;
typedef struct _cairo_surface cairo_surface_t;
typedef struct { double x_bearing,y_bearing,width,height,x_advance,y_advance; } cairo_text_extents_t;
extern cairo_surface_t *cairo_image_surface_create(int,int,int);
extern unsigned char *cairo_image_surface_get_data(cairo_surface_t *);
extern int cairo_image_surface_get_stride(cairo_surface_t *);
extern int cairo_surface_status(cairo_surface_t *);
extern void cairo_surface_destroy(cairo_surface_t *);
extern void cairo_surface_flush(cairo_surface_t *);
extern cairo_t *cairo_create(cairo_surface_t *);
extern void cairo_destroy(cairo_t *);
extern void cairo_set_source_rgba(cairo_t *,double,double,double,double);
extern void cairo_set_operator(cairo_t *,int);
extern void cairo_rectangle(cairo_t *,double,double,double,double);
extern void cairo_arc(cairo_t *,double,double,double,double,double);
extern void cairo_fill(cairo_t *);
extern void cairo_paint(cairo_t *);
extern void cairo_move_to(cairo_t *,double,double);
extern void cairo_select_font_face(cairo_t *,const char *,int,int);
extern void cairo_set_font_size(cairo_t *,double);
extern void cairo_text_extents(cairo_t *,const char *,cairo_text_extents_t *);
extern void cairo_show_text(cairo_t *,const char *);
enum { CAIRO_FORMAT_ARGB32=0,CAIRO_OPERATOR_SOURCE=1,CAIRO_OPERATOR_OVER=2,
       CAIRO_FONT_SLANT_NORMAL=0, CAIRO_FONT_WEIGHT_BOLD=1 };
#endif

enum { PROGRESS=4 };
static struct {
    uint32_t fb,w,h,pitch;
    uint8_t *pixels;
    size_t size;
    cairo_surface_t *canvas;
} rail;

static void progress_free(void)
{
    if(rail.fb&&icon!=PROGRESS)drmModeRmFB(fd,rail.fb);
    if(rail.canvas)cairo_surface_destroy(rail.canvas);
    if(rail.pixels)munmap(rail.pixels,rail.size);
    memset(&rail,0,sizeof rail);
}

static int progress_init(void)
{
    unsigned w=(base.orig[W]*88/100)&~3u,h=(base.orig[W]*76/1000)&~3u;
    struct drm_mode_create_dumb b={.width=w,.height=h,.bpp=32};
    if(drmIoctl(fd,DRM_IOCTL_MODE_CREATE_DUMB,&b))return -1;
    struct drm_mode_map_dumb map={.handle=b.handle};
    if(b.pitch>=4*w && b.size>=(uint64_t)b.pitch*h &&
       !drmIoctl(fd,DRM_IOCTL_MODE_MAP_DUMB,&map)){
        void *pixels=mmap(NULL,b.size,PROT_READ|PROT_WRITE,MAP_SHARED,fd,map.offset);
        if(pixels!=MAP_FAILED){
            uint32_t hs[4]={b.handle},ps[4]={b.pitch},offsets[4]={0};
            rail.w=w;rail.h=h;rail.pitch=b.pitch;rail.size=b.size;rail.pixels=pixels;
            rail.canvas=cairo_image_surface_create(CAIRO_FORMAT_ARGB32,w,h);
            if(!cairo_surface_status(rail.canvas)&&
               drmModeAddFB2(fd,w,h,DRM_FORMAT_ARGB8888,hs,ps,offsets,&rail.fb,0))
                rail.fb=0;
        }
    }
    struct drm_mode_destroy_dumb destroy={.handle=b.handle};
    drmIoctl(fd,DRM_IOCTL_MODE_DESTROY_DUMB,&destroy);
    if(!rail.fb){progress_free();return -1;}
    return 0;
}

static void clock_string(char *s,size_t cap,int64_t ms)
{
    unsigned sec=(unsigned)(ms/1000);
    if(sec>=3600)snprintf(s,cap,"%u:%02u:%02u",sec/3600,sec/60%60,sec%60);
    else snprintf(s,cap,"%02u:%02u",sec/60,sec%60);
}

static void caption(cairo_t *c,const char *s,double x,double align)
{
    cairo_text_extents_t ext;
    cairo_text_extents(c,s,&ext);
    cairo_move_to(c,x-align*ext.x_advance,rail.h*.44);
    cairo_show_text(c,s);
}

static void draw_progress(int64_t pos,int64_t duration,int dragging)
{
    const double pi=3.141592653589793;
    double w=rail.w,h=rail.h,r=h*.21;
    double left=(w-base.orig[W]*.8)/2, length=w-2*left;
    double fraction=duration<=0?0:pos>duration?1:(double)pos/duration;
    double y=h*.70,x=left+length*fraction;
    char time[32];
    cairo_t *c=cairo_create(rail.canvas);
    cairo_set_operator(c,CAIRO_OPERATOR_SOURCE);
    cairo_set_source_rgba(c,0,0,0,0);
    cairo_paint(c);
    cairo_set_operator(c,CAIRO_OPERATOR_OVER);
    cairo_set_source_rgba(c,.035,.05,.1,.88);
    cairo_arc(c,w-r,r,r,-pi/2,0);cairo_arc(c,w-r,h-r,r,0,pi/2);
    cairo_arc(c,r,h-r,r,pi/2,pi);cairo_arc(c,r,r,r,pi,pi*1.5);cairo_fill(c);
    cairo_select_font_face(c,"DejaVu Sans",CAIRO_FONT_SLANT_NORMAL,CAIRO_FONT_WEIGHT_BOLD);
    cairo_set_font_size(c,h*.255);
    cairo_set_source_rgba(c,1,1,1,1);
    clock_string(time,sizeof time,pos);caption(c,time,left,0);
    if(duration>0)clock_string(time,sizeof time,duration);
    else snprintf(time,sizeof time,"--:--");
    caption(c,time,w-left,1);
    cairo_set_source_rgba(c,.85,.89,1,.34);
    cairo_rectangle(c,left,y-h*.035,length,h*.07);cairo_fill(c);
    if(duration>0){
        cairo_set_source_rgba(c,dragging?1:.24,dragging?.46:.73,dragging?.63:1,1);
        snprintf(time,sizeof time,"%.1f%%",fraction*100);
        caption(c,time,w*.5,.5);
        cairo_rectangle(c,left,y-h*.035,x-left,h*.07);cairo_fill(c);
        cairo_arc(c,x,y,h*(dragging?.135:.095),0,2*pi);cairo_fill(c);
        cairo_set_source_rgba(c,1,1,1,1);
        cairo_arc(c,x,y,h*(dragging?.078:.065),0,2*pi);cairo_fill(c);
    }
    cairo_destroy(c);
    cairo_surface_flush(rail.canvas);
    const uint8_t *src=cairo_image_surface_get_data(rail.canvas);
    int stride=cairo_image_surface_get_stride(rail.canvas);
    for(unsigned j=0;j<rail.h;j++)
        memcpy(rail.pixels+j*rail.pitch,src+j*stride,rail.w*4);
}

void display_progress(int64_t position_ms,int64_t duration_ms,int dragging)
{
    if(fd<0||!badge.id||sliding)return;
    if(position_ms<0){if(icon==PROGRESS)display_hint(0);return;}
    if(!rail.fb&&progress_init())return;
    draw_progress(position_ms,duration_ms,dragging);
    if(icon==PROGRESS)return;
    uint64_t v[N]={[FB]=rail.fb,[CRTC]=base.orig[CRTC],
        [W]=rail.w,[H]=rail.h,[SW]=rail.w<<16,[SH]=rail.h<<16,
        [X]=((base.orig[W]-rail.w)/2)&~1u,[Y]=(base.orig[H]*96/100-rail.h)&~1u,
        [COLOR]=badge.orig[COLOR],[Z]=black?2:3,[ALPHA]=65535};
    if(!commit(NULL,0,&badge,v,1)&&!commit(NULL,0,&badge,v,0))icon=PROGRESS;
}

/* RK3528 compositor for a Slint-owned background. No video decoder, NV12
 * plane, media URLs or display modesets. See rkstage.c for the MPP backend. */
#define _GNU_SOURCE
#define WINDOW_FX 1
#define FX_BACKDROP 1
#include "rkpanel.h"

static int motion_commit(drmModeAtomicReq *r,int test){
    return drmModeAtomicCommit(dev,r,test?DRM_MODE_ATOMIC_TEST_ONLY:0,NULL);
}
static unsigned background_updates(void){return 0;}
#include "rkfx.h"

// Use only installed, trusted images. The private UI framebuffer
// must never be our background cache (it can contain login or account data).
// Opaque GdkPixbuf API, shipped on the reference image without GTK headers.
typedef struct _GdkPixbuf PixelImage;
extern PixelImage *gdk_pixbuf_new_from_file_at_scale(const char *,int,int,int,void *);
extern int gdk_pixbuf_get_n_channels(const PixelImage *);
extern int gdk_pixbuf_get_rowstride(const PixelImage *);
extern int gdk_pixbuf_get_width(const PixelImage *);
extern int gdk_pixbuf_get_height(const PixelImage *);
extern const unsigned char *gdk_pixbuf_read_pixels(const PixelImage *);
extern void g_object_unref(void *);

enum { RGB_W=960, RGB_H=720, RGB_BYTES=RGB_W*RGB_H*3 };
static const uint8_t *pending_rgb;
static uint32_t *static_pixels;
static int restore_static;
static int load_art(const char *path){
    struct stat st;
    if(lstat(path,&st) || !S_ISREG(st.st_mode) || st.st_uid || (st.st_mode&022) ||
       st.st_size<=0 || st.st_size>16*1024*1024)return -1;
    PixelImage *img=gdk_pixbuf_new_from_file_at_scale(path,W,H,0,NULL);
    if(!img)return -1;
    int n=gdk_pixbuf_get_n_channels(img),stride=gdk_pixbuf_get_rowstride(img);
    const uint8_t *rgb=gdk_pixbuf_read_pixels(img);
    int valid=rgb && (n==3||n==4) && stride>=W*n &&
        gdk_pixbuf_get_width(img)==W && gdk_pixbuf_get_height(img)==H;
    if(valid){
        #pragma omp parallel for num_threads(4) schedule(static)
        for(int y=0;y<H;y++){
            const uint8_t *p=rgb+y*stride;
            uint32_t *dst=backdrop+y*W;
            for(int x=0;x<W;x++,p+=n)dst[x]=0xff000000u|(p[0]<<16)|(p[1]<<8)|p[2];
        }
    }
    g_object_unref(img);
    return valid?0:-1;
}
static int static_art(void){
    return load_art("assets/coast.png") && load_art("assets/horizon.png") &&
           load_art("assets/horizon.svg");
}
static void backdrop_receive(int fd){
    // Only an immutable 960x720 RGB frame from the sandboxed software path.
    // New frames replace one pending mapping. No scaling in the playback loop.
    const uint8_t *next=fd<0?NULL:texture_map(fd,RGB_BYTES);
    if(fd>=0 && !next)return;
    if(pending_rgb)munmap((void *)pending_rgb,RGB_BYTES);
    pending_rgb=next;
    restore_static=fd<0;
}
static void backdrop_prepare(void){
    if(restore_static){
        if(backdrop!=static_pixels)free(backdrop);
        backdrop=static_pixels;
        restore_static=0;
    }
    if(!pending_rgb)return;
    if(backdrop==static_pixels){
        uint32_t *tmp=malloc(FBYTES);
        if(!tmp)return;
        backdrop=tmp;
    }
    // Only on a new gesture. Convert one frame, never one per animation tick.
    #pragma omp parallel for num_threads(4) schedule(static)
    for(int y=0;y<H;y++){
        const uint8_t *p=pending_rgb+((2*y+1)*RGB_H/(2*H))*RGB_W*3;
        uint32_t *dst=backdrop+y*W;
        for(int x=0;x<W;x++){
            const uint8_t *rgb=p+3*((2*x+1)*RGB_W/(2*W));
            dst[x]=0xff000000u|(rgb[0]<<16)|(rgb[1]<<8)|rgb[2];
        }
    }
    munmap((void *)pending_rgb,RGB_BYTES);
    pending_rgb=NULL;
}

static int ambient(int light,int initial){
    drmModeAtomicReq *r=drmModeAtomicAlloc();
    if(!r)return -1;
    int rc=dim(r,light);
    if(initial)rc=rc||place(r,shade,black,shade_w,shade_h,3)||motion_commit(r,1);
    if(!rc)rc=motion_commit(r,0);
    drmModeAtomicFree(r);
    if(!rc)shown_light=light;
    return rc;
}
static int wait_ms(void){
    if(!fx.kind)return -1;
    if(fx.dirty || (fx.kind!=F_DRAG && (fx.painted ||
                   (fx.opening && fx.intro<INTRO_STEPS))))return 0;
    if(fx.preparing)return 2;
    // A stationary finger, paused music or PAINT handshake waits for the
    // next message or watchdog. No timer polling while the desktop is idle.
    double left=(fx.deadline-now())*1000;
    return left>0?(int)left+1:0;
}
static int run(int light){
    int changed=0;
    while(!stopping){
        struct pollfd fds[]={{0,POLLIN,0},{fx.sock,POLLIN,0}};
        int n=poll(fds,2,wait_ms());
        if(n<0 && errno==EINTR)continue;
        if(n<0)return 6;
        if(fds[1].revents&(POLLERR|POLLNVAL|POLLHUP))break;
        if(fds[0].revents){
            unsigned char request[64];
            ssize_t got=read(0,request,sizeof request);
            if(got<=0)break;
            for(int i=0;i<got;i++){
                if(!request[i])return 0;
                if(request[i]>=20 && request[i]<=100){light=request[i];changed=1;}
            }
        }
        if(changed && (fx.kind==F_DOCK || fx.kind==F_RECORD)){
            shown_light=light;
            fx.drawn[0]=fx.drawn[1]=0;
            fx.dirty=1;
            changed=0;
        }
        if((fds[1].revents || fx.kind) && ftick(fx.sock))return 7;
        if(!fx.kind && restore_static)backdrop_prepare();
        if(changed && !fx.kind){
            if(ambient(light,0))return 8;
            changed=0;
        }
    }
    return 0;
}

int main(int argc,char **argv){
    const char *channel=getenv("SLINT_FX_FD");
    if(argc!=3 || strcmp(argv[1],"--effects") || !channel)return 2;
    fx.sock=atoi(channel);
    int light=atoi(argv[2]),type=0;
    socklen_t len=sizeof type;
    if(light<20 || light>100 || fx.sock<=2 ||
       getsockopt(fx.sock,SOL_SOCKET,SO_TYPE,&type,&len) || type!=SOCK_SEQPACKET)return 2;
    signal(SIGINT,stop);signal(SIGTERM,stop);signal(SIGPIPE,SIG_IGN);
    backdrop=malloc(FBYTES);
    if(!backdrop || static_art()){fprintf(stderr,"FX missing trusted desktop art\n");return 3;}
    static_pixels=backdrop;
    if(identify(0) || black_buffer() || finit_buffers()){
        fprintf(stderr,"FX unsupported display or buffers\n");
        return 4;
    }
    // Warm both transient surfaces before accepting PRIME. No capture here.
    #pragma omp parallel for num_threads(4) schedule(static)
    for(int y=0;y<H;y++){
        memset(fx.a+y*W,0,W*4);
        memset(fx.b+y*W,0,W*4);
    }
    fx_layers();
    if(ambient(light,1)){
        drmModeRmFB(dev,black);black=0;
        shade_w=W;shade_h=H;
        if(black_buffer() || ambient(light,1))return 5;
    }
    fx_ready();
    int rc=run(light);
    if(ffinish(4))rc=9;
    if(restore())rc=10;
    if(!fx.live)fclear();
    if(black)drmModeRmFB(dev,black);
    if(pending_rgb)munmap((void *)pending_rgb,RGB_BYTES);
    if(backdrop!=static_pixels)free(backdrop);
    free(static_pixels);
    close(dev);
    return rc;
}

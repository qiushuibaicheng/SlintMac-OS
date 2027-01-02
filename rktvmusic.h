/* Private TV music plane. No UI capture or fbdev mappings and no window
 * protocol. The active scaler always targets the mode checked in rkpanel.h. */
#if !defined(TV_WALL) || defined(WINDOW_FX)
#error rktvmusic requires the isolated TV backend
#endif
#include <arm_neon.h>
#include <limits.h>
#include <math.h>
#include <omp.h>
#include <sys/socket.h>

enum { F_RECORD=13, F_PULSE, F_FINISH, F_WORDS, F_CLEAR };
typedef struct {int32_t x,y,w,h;} Box;
typedef struct {int32_t op,token; Box src,dst; int32_t dock,flags;} Motion;
_Static_assert(sizeof(Motion)==48,"music_stage packet");
typedef struct {uint32_t argb,handle,pitch; size_t size; uint8_t *map;} Surface;
static struct {
    int sock,live,kind,token,side,painted,dirty,disabled,drawn[2];
    int frames,late,max_gap;
    uint64_t seq;
    double begun,deadline;
    Surface buf[2];
} fx={.sock=-1};
static int record_ready;

/* The record sampler uses the dock's two NEON interpolation primitives.
 * No dock assets are loaded or accepted over this socket. */
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-function"
#include "rkdock.h"
#pragma GCC diagnostic pop
#include "rkrecord.h"
static int fpresent(void);
static int ffinish(int reason);
#include "rkmusic.h"
_Static_assert(REC_CANVAS_W%4==0 && SONG_X+WORD_W<=REC_CANVAS_W &&
               MV_TOP+MV_H<=REC_CANVAS_H && REC_BEAT_Y+64<=REC_CANVAS_H &&
               REC_X+REC_R<SONG_X && REC_Y+REC_R<REC_BEAT_Y,"music bounds");

static int tv_surface(Surface *s){
    struct drm_mode_create_dumb d={.width=REC_CANVAS_W,.height=REC_CANVAS_H,.bpp=32};
    if(ioctl(dev,DRM_IOCTL_MODE_CREATE_DUMB,&d))return -1;
    s->size=d.size;s->handle=d.handle;s->pitch=d.pitch;
    if(d.pitch<REC_CANVAS_W*4 || (uint64_t)d.pitch*REC_CANVAS_H>d.size)return -1;
    struct drm_mode_map_dumb a={.handle=d.handle};
    if(ioctl(dev,DRM_IOCTL_MODE_MAP_DUMB,&a))return -1;
    s->map=mmap(NULL,d.size,PROT_READ|PROT_WRITE,MAP_SHARED,dev,a.offset);
    if(s->map==MAP_FAILED){s->map=NULL;return -1;}
    uint32_t hs[4]={d.handle},ps[4]={d.pitch},off[4]={0};
    return drmModeAddFB2(dev,REC_CANVAS_W,REC_CANVAS_H,DRM_FORMAT_ARGB8888,
                         hs,ps,off,&s->argb,0);
}
static void tv_free(void){
    for(int i=0;i<2;i++){
        Surface *s=&fx.buf[i];
        if(s->map)munmap(s->map,s->size);
        if(s->argb)drmModeRmFB(dev,s->argb);
        if(s->handle){
            struct drm_mode_destroy_dumb d={.handle=s->handle};
            ioctl(dev,DRM_IOCTL_MODE_DESTROY_DUMB,&d);
        }
        *s=(Surface){0};
    }
    if(fx.sock>=0)close(fx.sock);
    fx.sock=-1;
}

/* A negative side selects the original AR24 black dimmer. Music pixels
 * already include the attenuation, so its plane alpha must be opaque.
 * After the first frame only the shade FB_ID changes, at blocking vblank. */
static int tv_flip(int side,int test){
    drmModeAtomicReq *r=drmModeAtomicAlloc();
    if(!r)return -1;
    int rc;
    if(side<0)rc=place(r,shade,black,shade_w,shade_h,3)||dim(r,shown_light);
    else if(fx.live)rc=add(r,shade,"FB_ID",fx.buf[side].argb);
    else rc=place(r,shade,fx.buf[side].argb,REC_CANVAS_W,REC_CANVAS_H,3)||
            add(r,shade,"alpha",65535);
    if(!rc)rc=drmModeAtomicCommit(dev,r,test?DRM_MODE_ATOMIC_TEST_ONLY:0,NULL);
    drmModeAtomicFree(r);
    return rc;
}
static int fpresent(void){
    if(tv_flip(fx.side,0))return -1;
    fx.live=1;fx.side^=1;
    uint64_t seq,ns;
    if(!drmCrtcGetSequence(dev,crtc,&seq,&ns)){
        if(fx.seq && seq>fx.seq){
            int gap=(int)(seq-fx.seq);
            fx.late+=gap-1;
            if(gap>fx.max_gap)fx.max_gap=gap;
        }
        fx.seq=seq;
    }
    fx.frames++;
    return 0;
}
static int ffinish(int reason){
    if(!fx.kind)return 0;
    if(fx.live && tv_flip(-1,0) && tv_flip(-1,0))return -1;
    if(fx.frames>1)fprintf(stderr,
        "TV music frames=%d late=%d gap=%d ms=%.1f end=%d\n",
        fx.frames,fx.late,fx.max_gap,(now()-fx.begun)*1000,reason);
    fx.live=fx.kind=fx.painted=fx.dirty=0;
    rec_clear();
    memset(&playing,0,sizeof playing);
    if(reason==1||reason==3){printf("music-reset\n");fflush(stdout);}
    return 0;
}

/* Decompression and allocation can span several refreshes. Complete them
 * before the first wallpaper frame, then test the final plane combination. */
static void tv_prepare(void){
    const char *channel=getenv("SLINT_FX_FD");
    if(!channel||!access("/run/slint-os/no-record-layer",F_OK))return;
    char *end;
    long fd=strtol(channel,&end,10);
    int type=0,domain=0;
    socklen_t len=sizeof(type);
    if(*end||fd<=2||fd>INT_MAX ||
       getsockopt((int)fd,SOL_SOCKET,SO_TYPE,&type,&len)||type!=SOCK_SEQPACKET||
       getsockopt((int)fd,SOL_SOCKET,SO_DOMAIN,&domain,&len)||domain!=AF_UNIX)return;
    fx.sock=(int)fd;
    mv_load();
    if(!movie.ready){fprintf(stderr,"TV music scenes unavailable\n");tv_free();return;}
    pet_load();
    if(tv_surface(&fx.buf[0])||tv_surface(&fx.buf[1])){
        perror("TV music buffers");
        tv_free();
    }
}
static void tv_ready(void){
    if(fx.sock>=0){
        if(tv_flip(0,1)||tv_flip(1,1)||tv_flip(-1,1)){
            perror("TV music plane test");
            tv_free();
        }else record_ready=1;
    }
    printf("ready%s\n",record_ready?" record":"");
    fflush(stdout);
}

/* Accept only the five music opcodes. Validate sealed pixel buffers in the
 * shared renderer and close every received descriptor, even on truncation. */
static int tv_receive(void){
    for(int i=0;i<96;i++){
        Motion m;
        struct iovec io={&m,sizeof m};
        union {struct cmsghdr align; unsigned char bytes[CMSG_SPACE(2*sizeof(int))];} ctrl;
        struct msghdr msg={.msg_iov=&io,.msg_iovlen=1,.msg_control=ctrl.bytes,
                           .msg_controllen=sizeof ctrl.bytes};
        ssize_t n=recvmsg(fx.sock,&msg,MSG_DONTWAIT|MSG_CMSG_CLOEXEC);
        if(n<0)return errno==EAGAIN||errno==EINTR?0:-1;
        int file=-1,valid=n==sizeof m && !(msg.msg_flags&(MSG_CTRUNC|MSG_TRUNC));
        for(struct cmsghdr *h=CMSG_FIRSTHDR(&msg);h;h=CMSG_NXTHDR(&msg,h)){
            if(h->cmsg_level!=SOL_SOCKET||h->cmsg_type!=SCM_RIGHTS)continue;
            int *files=(int *)CMSG_DATA(h);
            for(size_t j=0;j<(h->cmsg_len-CMSG_LEN(0))/sizeof(int);j++){
                if(file<0)file=files[j];else{valid=0;close(files[j]);}
            }
        }
        int rc=0;
        if(valid && m.op>=F_RECORD && m.op<=F_CLEAR &&
           ((m.op==F_RECORD||m.op==F_WORDS)==(file>=0)))rc=music_packet(m,file);
        if(file>=0)close(file);
        if(rc)return -1;
        if(!record_ready)return ffinish(2);
        if(!n)break;
    }
    return 0;
}

/* Both TV modes service the same stdin and seqpacket socket. The listening
 * view is opaque, so keep the last MPP frame pinned until it closes. */
static int tv_step(int *light,int *changed,int effects){
    int idle=effects||(wall.paused&&wall.front);
    int timeout=idle?-1:0;
    if(fx.kind){
        double left=(fx.deadline-now())*1000;
        timeout=fx.dirty||fx.painted||left<=0?0:(int)left+1;
    }
    struct pollfd fds[]={{0,POLLIN,0},{fx.sock,POLLIN,0}};
    int n=poll(fds,2,timeout);
    if(n<0)return errno==EINTR?0:-1;
    if(fds[0].revents){
        unsigned char buf[64];
        ssize_t got=read(0,buf,sizeof(buf));
        if(got<=0){stopping=1;return 0;}
        for(int i=0;i<got;i++){
            if(!buf[i]){stopping=1;return 0;}
            if(buf[i]<=2){wall.paused=buf[i]==1;wall.last=0;}
            if(buf[i]>=20&&buf[i]<=100){*light=buf[i];*changed=1;}
        }
    }
    if(*changed && fx.kind){
        shown_light=*light;
        fx.drawn[0]=fx.drawn[1]=0;
        fx.dirty=1;*changed=0;
    }
    if(fds[1].revents&(POLLERR|POLLNVAL|POLLHUP)){
        if(ffinish(4))return -1;
        record_ready=0;
        tv_free();
        printf("music-off\n");fflush(stdout);
    }else if((fds[1].revents&POLLIN)&&tv_receive())return -1;
    if(fx.kind){
        if(*changed){shown_light=*light;*changed=0;}
        wall.last=0;
        if(now()>=fx.deadline)return ffinish(3);
        return music_tick();
    }
    if(*changed && (effects||(wall.paused&&wall.front))){
        shown_light=*light;*changed=0;
        return tv_flip(-1,0);
    }
    return 0;
}

/* Static desktops own precisely one previously idle plane. Do not even
 * resubmit the UI's original properties when detaching it. */
static int tv_detach(void){
    drmModeAtomicReq *r=drmModeAtomicAlloc();
    if(!r)return -1;
    int rc=0;
    for(int i=0;i<nprops;i++){
        struct property *p=&props[i];
        if(p->obj==shade && (!strcmp(p->name,"FB_ID")||!strcmp(p->name,"CRTC_ID")||
           !strcmp(p->name,"zpos")||!strcmp(p->name,"alpha")))
            rc|=add(r,shade,p->name,p->orig);
    }
    if(!rc)rc=drmModeAtomicCommit(dev,r,0,NULL);
    drmModeAtomicFree(r);
    return rc;
}
static int tv_effects(int light){
    if(identify(0)||black_buffer())return 3;
    shown_light=light;
    if(tv_flip(-1,1)){
        drmModeRmFB(dev,black);black=0;
        shade_w=W;shade_h=H;
        if(black_buffer()||tv_flip(-1,1))return 5;
    }
    if(tv_flip(-1,0))return 5;
    tv_prepare();
    tv_ready();
    int changed=0,rc=0;
    while(!stopping){
        if(tv_step(&light,&changed,1)){rc=7;break;}
    }
    if(ffinish(4))rc=9;
    if(tv_detach())rc=10;
    tv_free();
    if(black)drmModeRmFB(dev,black);
    close(dev);
    return rc;
}

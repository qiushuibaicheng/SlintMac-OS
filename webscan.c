/* A single compositor for a private TV browser session. This loop runs
 * in the listener before fork. No GTK, network, URLs or audio processing. */
#define _GNU_SOURCE
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
#include "webscan.h"

static struct WebPlane *plane;
static int control=-1,stats=-1,owner=-1;
static int64_t last,started,logged;
static uint64_t sequence,stamp;
static unsigned frames,missed,repeat,slow,skipped;
static volatile sig_atomic_t stopping;
/* Private control memfd. The grant at 0 is independent of cursor activity.
 * The compositor owns byte 8. GTK writes a single position at offset 16. */
static int pointer_state=-1;

static void publish_pointer(int visible)
{
    unsigned char next=webplane_pointer_ready(plane)?(visible?2:1):0;
    if(control>=0 && pointer_state!=next &&
       pwrite(control,&next,1,8)==1)pointer_state=next;
}

static void stop(int signo)
{
    (void)signo;
    stopping=1;
}

static int64_t now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC,&ts);
    return ts.tv_sec*1000000LL+ts.tv_nsec/1000;
}

int webscan_requested(void)
{
    int64_t until;
    if(control<0 || pread(control,&until,sizeof until,0)!=sizeof until)return 0;
    int64_t left=until-now();
    return left>0 && left<=2000000;
}

static void pointer_for_flip(void)
{
    if(!webplane_pointer_ready(plane))return;
    struct {int64_t sent; int32_t x,y;} pos;
    if(pread(control,&pos,sizeof pos,16)==sizeof pos){
        int64_t t=now();
        if(pos.sent>0 && pos.sent<=t && t-pos.sent<1300000 &&
           pos.x>=0 && pos.x<1920 && pos.y>=0 && pos.y<1080){
            webplane_pointer(plane,pos.x,pos.y);
            return;
        }
    }
    webplane_pointer(plane,-1,-1);
}

/* Numeric, capped runtime telemetry. Phase 0 ready, 1 active, 2 closed.
 * CRTC microseconds, first CRTC microseconds, frames, lost vblanks,
 * repeated sequence, long intervals, latest clock error (us), errno, skips. */
static void report(int phase,int64_t error,int code)
{
    if(stats<0)return;
    if(lseek(stats,0,SEEK_CUR)>65536){
        if(ftruncate(stats,0) || lseek(stats,0,SEEK_SET)<0)return;
    }
    dprintf(stats,"%d %lld %lld %u %u %u %u %lld %d %u\n",phase,
            (long long)(stamp/1000),(long long)started,frames,missed,repeat,
            slow,(long long)error,code,skipped);
    logged=now();
}

int webscan_open(void)
{
    const char *a=getenv("SLINT_TV_CONTROL"),*b=getenv("SLINT_TV_REPORT"),
               *level=getenv("SLINT_TV_LEVEL");
    if(!a || !b || !level)return 0;
    control=atoi(a);stats=atoi(b);
    if(control<=2 || stats<=2 || control==stats){control=stats=-1;return 0;}
    plane=webplane_open(atoi(level));
    if(!plane){report(-1,0,errno);control=-1;return 0;}
    struct sigaction action={.sa_handler=stop};
    sigemptyset(&action.sa_mask);
    sigaction(SIGTERM,&action,NULL);
    publish_pointer(0);
    report(0,0,0);
    return 1;
}

void webscan_detach(void)
{
    webplane_child_detach(plane);
    signal(SIGTERM,SIG_DFL);
    if(stats>=0)close(stats);
    stats=-1;
}

static void hide(void)
{
    if(owner<0)return;
    if(webplane_hide(plane)){
        webplane_close(plane);
        plane=NULL;
    }
    publish_pointer(0);
    report(2,0,0);
    owner=-1;
    last=started=logged=0;
    sequence=stamp=frames=missed=repeat=slow=skipped=0;
}

void webscan_close(void)
{
    hide();
    webplane_close(plane);
    plane=NULL;
}

static int display(int index,int dma,SlintCodecMsg *m)
{
    if(!plane || (owner>=0 && owner!=index))return 0;
    int64_t lead=m->pts-now();
    if(lead < -120000 || lead>250000 || !webscan_requested()){
        hide();
        return 0;
    }
    skipped+=m->flags;
    /* Bound A/V skew after a stall. Keep the current buffer attached
     * while the decoder catches up, without blocking for another vblank. */
    if(owner==index && lead < -37000){
        skipped++;
        return 2;
    }
    /* A blocking flip lands on the next vblank. Wait until just inside
     * that interval. Re-check the UI grant during every longer wait. */
    while(lead>11000){
        usleep(lead>20000?9000:lead-11000);
        if(stopping || !webscan_requested()){hide();return 0;}
        lead=m->pts-now();
    }
    pointer_for_flip();
    if(webplane_show(plane,dma,m)){
        publish_pointer(0);
        report(-2,lead,errno);
        hide();
        return 0;
    }
    uint64_t seq=0,ns=0;
    webplane_stamp(plane,&seq,&ns);
    owner=index;last=now();
    publish_pointer(1);
    if(!frames)started=ns/1000;
    else if(stamp && ns){
        if(seq>sequence+1)missed+=seq-sequence-1;
        if(seq==sequence)repeat++;
        if(ns>stamp+48000000)slow++;
    }
    sequence=seq;stamp=ns;frames++;
    if(last-logged>=1000000)report(1,last-m->pts,0);
    return 1;
}

static int read_frame(int index,int sock)
{
    SlintCodecMsg m;
    struct iovec io={&m,sizeof m};
    union {struct cmsghdr align;unsigned char data[CMSG_SPACE(sizeof(int))];} c;
    struct msghdr packet={.msg_iov=&io,.msg_iovlen=1,.msg_control=c.data,.msg_controllen=sizeof c.data};
    ssize_t n=recvmsg(sock,&packet,MSG_CMSG_CLOEXEC);
    if(n<=0)return -1;
    struct cmsghdr *h=CMSG_FIRSTHDR(&packet);
    int fd=-1;
    if(h && h->cmsg_level==SOL_SOCKET && h->cmsg_type==SCM_RIGHTS && h->cmsg_len==CMSG_LEN(sizeof fd))
        __builtin_memcpy(&fd,CMSG_DATA(h),sizeof fd);
    int ok=n==sizeof m && !(packet.msg_flags&(MSG_TRUNC|MSG_CTRUNC));
    int active=(ok && fd>=0 && m.op==SC_FRAME)?display(index,fd,&m):0;
    if(fd>=0)close(fd);
    if(!active && index==owner)hide();
    return send(sock,&active,sizeof active,MSG_NOSIGNAL|MSG_DONTWAIT)==sizeof active?0:-1;
}

int webscan_wait(int channels[SC_TV_STREAMS])
{
    while(!stopping){
        struct pollfd fds[1+SC_TV_STREAMS]={{0,POLLIN,0}};
        for(int i=0;i<SC_TV_STREAMS;i++){
            fds[i+1].fd=channels[i];
            fds[i+1].events=POLLIN;
        }
        int n=poll(fds,1+SC_TV_STREAMS,owner>=0?12:-1);
        if(n<0){if(errno==EINTR)continue;return -1;}
        if(owner>=0 && (!webscan_requested() || now()-last>220000))hide();
        for(int i=0;i<SC_TV_STREAMS;i++)if(fds[i+1].revents){
            if(read_frame(i,channels[i])){
                if(i==owner)hide();
                close(channels[i]);
                channels[i]=-1;
            }
        }
        if(fds[0].revents)return 0;
    }
    return -1;
}

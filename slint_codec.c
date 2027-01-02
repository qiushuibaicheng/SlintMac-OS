/* A single-purpose decoder for sandboxed WebKit clients. fd 0 is a private
 * listening socket from browser.py. No networking, file or URL demuxers. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <unistd.h>
#include <libavcodec/avcodec.h>
#include <libavutil/hwcontext_drm.h>
#include <libavutil/time.h>
#include "rkdisplay.h"
#include "slint_codec_ipc.h"
#include "webscan.h"

enum { SCAN_QUEUE=5 };
typedef struct {
    AVCodecContext *decoder;
    AVPacket *packet;
    AVFrame *held[SC_MAX_LEASES];
    uint32_t id[SC_MAX_LEASES], serial;
    SlintCodecMsg layout[SC_MAX_LEASES];
    int channel,active,extra;
    AVFrame *front,*queued[SCAN_QUEUE];
    unsigned count,first;
    int sending, draining, pull;
} Session;

static int reply(int sock, SlintCodecMsg *m, int fd);

/* Keep the current and the pending scanout buffers referenced. A successful
 * blocking DRM flip retires only the preceding frame, never the new front. */
static int advance(Session *s)
{
    if(!s->count)return 1;
    int active=0;
    if(recv(s->channel,&active,sizeof active,0)!=sizeof active)return 0;
    AVFrame *next=s->queued[s->first];
    s->queued[s->first]=NULL;
    s->first=(s->first+1)%SCAN_QUEUE;
    s->count--;
    if(active!=2)av_frame_free(&s->front); /* 2 keeps the old front. */
    s->active=active!=0;
    if(active==1)s->front=next;
    else av_frame_free(&next);
    return 1;
}

static int withdraw(Session *s)
{
    while(s->count)if(!advance(s))return 0;
    if(s->active){
        SlintCodecMsg stop={.op=SC_FLUSH};
        if(!reply(s->channel,&stop,-1) ||
           recv(s->channel,&s->active,sizeof s->active,0)!=sizeof s->active)return 0;
        av_frame_free(&s->front);
    }
    return 1;
}

static int reply(int sock, SlintCodecMsg *m, int fd)
{
    m->magic=SLINT_CODEC_MAGIC;
    struct iovec data={m,sizeof(*m)};
    union { struct cmsghdr align; unsigned char buf[CMSG_SPACE(sizeof(int))]; } u={0};
    struct msghdr msg={.msg_iov=&data,.msg_iovlen=1};
    if(fd>=0){
        msg.msg_control=u.buf;
        msg.msg_controllen=sizeof(u.buf);
        struct cmsghdr *c=CMSG_FIRSTHDR(&msg);
        c->cmsg_level=SOL_SOCKET;
        c->cmsg_type=SCM_RIGHTS;
        c->cmsg_len=CMSG_LEN(sizeof(fd));
        memcpy(CMSG_DATA(c),&fd,sizeof(fd));
    }
    return sendmsg(sock,&msg,MSG_NOSIGNAL)==(ssize_t)sizeof(*m);
}

/* A large compressed AU must be immutable before we trust its size.
 * Invalid ancillary data terminates the per-stream process and its fds. */
static int receive(int sock, SlintCodecMsg *m, uint8_t **bytes)
{
    unsigned char small[SC_INLINE];
    struct iovec data[]={{m,sizeof(*m)},{small,sizeof(small)}};
    union {struct cmsghdr align;unsigned char buf[CMSG_SPACE(sizeof(int))];} u;
    struct msghdr msg={.msg_iov=data,.msg_iovlen=2,.msg_control=u.buf,.msg_controllen=sizeof(u.buf)};
    ssize_t n=recvmsg(sock,&msg,MSG_CMSG_CLOEXEC);
    if(n<(ssize_t)sizeof(*m) || (msg.msg_flags&(MSG_CTRUNC|MSG_TRUNC)) ||
       m->magic!=SLINT_CODEC_MAGIC || m->size>SC_MAX_AU ||
       (m->op==SC_OPEN && m->size>SC_MAX_EXTRA) ||
       (m->op!=SC_OPEN && m->op!=SC_AU && m->size))return 0;
    struct cmsghdr *c=CMSG_FIRSTHDR(&msg);
    *bytes=NULL;
    if(m->size && !(*bytes=av_mallocz(m->size+AV_INPUT_BUFFER_PADDING_SIZE)))return 0;
    if(m->size<=SC_INLINE){
        if(c || n!=(ssize_t)(sizeof(*m)+m->size))return 0;
        if(m->size)memcpy(*bytes,small,m->size);
        return 1;
    }
    if(n!=(ssize_t)sizeof(*m) || !c || c->cmsg_level!=SOL_SOCKET ||
       c->cmsg_type!=SCM_RIGHTS || c->cmsg_len!=CMSG_LEN(sizeof(int)) ||
       CMSG_NXTHDR(&msg,c))return 0;
    int fd;
    memcpy(&fd,CMSG_DATA(c),sizeof(fd));
    struct stat st;
    int seals=fcntl(fd,F_GET_SEALS);
    int required=F_SEAL_WRITE|F_SEAL_SHRINK|F_SEAL_GROW|F_SEAL_SEAL;
    int ok=seals>=0 && (seals&required)==required && !fstat(fd,&st) &&
           S_ISREG(st.st_mode) && st.st_size==m->size &&
           pread(fd,*bytes,m->size,0)==(ssize_t)m->size;
    close(fd);
    return ok;
}

static enum AVPixelFormat prime(AVCodecContext *ctx,const enum AVPixelFormat *formats)
{
    (void)ctx;
    for(;*formats!=AV_PIX_FMT_NONE;formats++)
        if(*formats==AV_PIX_FMT_DRM_PRIME)return *formats;
    return AV_PIX_FMT_NONE;
}

/* Feed pages may keep the previous video paused while prerolling the
 * next one. Only TV scanout may admit a third small stream. Check once
 * per extra OPEN, never per frame or for the two regular decoders. */
enum { EXTRA_PIXELS=1280*720, EXTRA_HEADROOM_KIB=512*1024 };

static int has_headroom(void)
{
    FILE *mem=fopen("/proc/meminfo","re");
    if(!mem)return 0;
    char line[128];
    unsigned long kib=0;
    while(fgets(line,sizeof line,mem))
        if(sscanf(line,"MemAvailable: %lu",&kib)==1)break;
    fclose(mem);
    return kib>=EXTRA_HEADROOM_KIB;
}

static int configure(Session *s,const SlintCodecMsg *m,uint8_t **bytes)
{
    if(s->decoder || !video_size_ok(m->width,m->height) ||
       (m->codec!=SC_H264 && m->codec!=SC_H265))return 0;
    if(s->extra && (m->width*m->height>EXTRA_PIXELS || !has_headroom()))return 0;
    const AVCodec *codec=avcodec_find_decoder_by_name(m->codec==SC_H264?"h264_rkmpp":"hevc_rkmpp");
    if(!codec || !(s->decoder=avcodec_alloc_context3(codec)))return 0;
    AVCodecContext *d=s->decoder;
    d->width=m->width;d->height=m->height;
    d->max_pixels=s->extra?EXTRA_PIXELS:VIDEO_PIXELS;
    d->pkt_timebase=(AVRational){1,1000000};
    d->extradata=*bytes;*bytes=NULL;
    d->extradata_size=m->size;
    d->get_format=prime;
    d->extra_hw_frames=SC_MAX_LEASES;
    AVDictionary *opt=NULL;
    av_dict_set(&opt,"afbc","0",0);
    int rc=avcodec_open2(d,codec,&opt);
    av_dict_free(&opt);
    return rc==0;
}

static int present(Session *s,int sock,int slot)
{
    AVFrame *f=s->held[slot];
    if(f->format!=AV_PIX_FMT_DRM_PRIME || !f->data[0] || !f->buf[0] ||
       f->width<1 || f->height<1 || f->width>VIDEO_SIDE || f->height>VIDEO_SIDE ||
       f->crop_left>=(size_t)f->width || f->crop_right>=(size_t)f->width-f->crop_left ||
       f->crop_top>=(size_t)f->height || f->crop_bottom>=(size_t)f->height-f->crop_top ||
       ((f->crop_left|f->crop_top)&1))return 0;
    int w=f->width-f->crop_left-f->crop_right,h=f->height-f->crop_top-f->crop_bottom;
    const AVDRMFrameDescriptor *d=(const void *)f->data[0];
    const AVDRMObjectDescriptor *o=&d->objects[0];
    const AVDRMLayerDescriptor *l=&d->layers[0];
    if(!video_size_ok(w,h) || (s->extra && f->width*f->height>EXTRA_PIXELS) ||
       d->nb_objects!=1 || d->nb_layers!=1 ||
       o->fd<0 || o->format_modifier || o->size>SC_MAX_FRAME ||
       l->format!=MKTAG('N','V','1','2') || l->nb_planes!=2)return 0;
    SlintCodecMsg m={.op=SC_FRAME,.pts=f->pts,.width=w,.height=h,.size=o->size};
    for(int i=0;i<2;i++){
        const AVDRMPlaneDescriptor *p=&l->planes[i];
        if(p->object_index || p->pitch<w || p->pitch>16384 || p->offset<0 ||
           (size_t)p->offset>o->size || (size_t)p->pitch<f->crop_left+w)return 0;
        size_t offset=p->offset+(f->crop_top>>i)*p->pitch+f->crop_left;
        if(offset+(size_t)((h>>i)-1)*p->pitch+w>o->size)return 0;
        m.offset[i]=offset;m.stride[i]=p->pitch;
    }
    if(!++s->serial)++s->serial;
    m.lease=s->id[slot]=s->serial;
    if(s->channel>=0 && webscan_requested() && w*9==h*16){
        /* After the first scanout has landed, stop sending extra copies to
         * WebKit before its next preview deadline. */
        if(!s->active && s->count && !advance(s))return 0;
        m.flags=SC_REQUESTED|(s->active?SC_VISIBLE:0);
        s->layout[slot]=m;
    }else if(!withdraw(s))return 0;
    s->pull=1;
    return reply(sock,&m,o->fd);
}

static int drive(Session *s,int sock)
{
    int i=0;
    while(i<SC_MAX_LEASES && s->id[i])i++;
    if(i==SC_MAX_LEASES)return 0;
    if(!s->held[i] && !(s->held[i]=av_frame_alloc()))return 0;
    int64_t until=av_gettime_relative()+1250000;
    while(1){
        if(s->sending){
            int rc=avcodec_send_packet(s->decoder,s->draining?NULL:s->packet);
            if(!rc){s->sending=0;av_packet_unref(s->packet);}
            else if(rc==AVERROR_EOF && s->draining){s->sending=0;break;}
            else if(rc!=AVERROR(EAGAIN))return 0;
        }
        int rc=avcodec_receive_frame(s->decoder,s->held[i]);
        if(!rc)return present(s,sock,i);
        if(rc==AVERROR_EOF && s->draining)break;
        if(rc!=AVERROR(EAGAIN))return 0;
        if(!s->sending && !s->draining)break;
        if(av_gettime_relative()>=until)return 0;
        av_usleep(900);
    }
    s->pull=0;
    return reply(sock,&(SlintCodecMsg){.op=SC_OK},-1);
}

static int request(Session *s,int sock,const SlintCodecMsg *m,uint8_t **bytes)
{
    if(m->op==SC_OPEN){
        if(!configure(s,m,bytes))return 0;
    }else if(!s->decoder)return 0;
    else if(m->op==SC_PRESENT){
        if(s->channel<0 || !webscan_requested())return 1;
        for(int i=0;i<SC_MAX_LEASES;i++)if(m->lease && m->lease==s->id[i]){
            SlintCodecMsg out=s->layout[i];
            if(out.lease!=m->lease || !(out.flags&SC_REQUESTED))return 1;
            s->layout[i].flags=0;
            int64_t t=av_gettime_relative();
            if(m->pts<t-120000 || m->pts>t+250000)return 1;
            if(s->count>=SCAN_QUEUE && !advance(s))return 0;
            unsigned j=(s->first+s->count)%SCAN_QUEUE;
            if(!(s->queued[j]=av_frame_clone(s->held[i])))return 0;
            const AVDRMFrameDescriptor *d=(const void *)s->queued[j]->data[0];
            out.pts=m->pts;
            out.flags=m->flags<=SC_MAX_CATCHUP?m->flags:0;
            if(!reply(s->channel,&out,d->objects[0].fd))return 0;
            s->count++;
            return 1;
        }
        return 0;
    }else if(m->op==SC_RELEASE){
        for(int i=0;i<SC_MAX_LEASES;i++)if(m->lease && m->lease==s->id[i]){
            av_frame_unref(s->held[i]);s->id[i]=0;
            return 1;
        }
        return 0;
    }else if(m->op==SC_FLUSH){
        if(!withdraw(s))return 0;
        av_packet_unref(s->packet);
        avcodec_flush_buffers(s->decoder);
        s->sending=s->draining=s->pull=0;
    }else if(m->op==SC_PULL)return s->pull && drive(s,sock);
    else if(!s->pull && !s->draining && (m->op==SC_AU || m->op==SC_EOS)){
        if(m->op==SC_AU){
            if(!m->size || m->pts<=0 || m->flags&~SC_KEY ||
               av_packet_from_data(s->packet,*bytes,m->size)<0)return 0;
            *bytes=NULL;
            s->packet->pts=m->pts;
            if(m->flags&SC_KEY)s->packet->flags|=AV_PKT_FLAG_KEY;
        }else s->draining=1;
        s->sending=1;
        return drive(s,sock);
    }else return 0;
    return reply(sock,&(SlintCodecMsg){.op=SC_OK},-1);
}

static void decode(int sock,int channel,int extra)
{
    /* A stalled driver call must not keep a decoder slot
     * indefinitely after WebKit has fallen back. Arm only in this child,
     * never while waiting for the viewer to resume a paused video. */
    signal(SIGALRM,SIG_DFL);
    sigset_t unblocked;
    sigemptyset(&unblocked);
    sigaddset(&unblocked,SIGALRM);
    sigprocmask(SIG_UNBLOCK,&unblocked,NULL);
    Session s={.packet=av_packet_alloc(),.channel=channel,.extra=extra};
    struct timeval timeout={.tv_sec=2};
    setsockopt(sock,SOL_SOCKET,SO_SNDTIMEO,&timeout,sizeof(timeout));
    if(channel>=0)setsockopt(channel,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof(timeout));
    /* Paused video may be idle indefinitely. The browser owns the socket. */
    while(s.packet){
        SlintCodecMsg m;
        uint8_t *bytes=NULL;
        int ok=receive(sock,&m,&bytes);
        alarm(4);
        if(ok)ok=request(&s,sock,&m,&bytes);
        av_free(bytes);
        if(!ok){reply(sock,&(SlintCodecMsg){.op=SC_ERROR},-1);break;}
        alarm(0);
    }
    alarm(4);
    if(channel>=0){
        withdraw(&s);
        close(channel);
        av_frame_free(&s.front);
        for(int i=0;i<SCAN_QUEUE;i++)av_frame_free(&s.queued[i]);
    }
    for(int i=0;i<SC_MAX_LEASES;i++)av_frame_free(&s.held[i]);
    av_packet_free(&s.packet);
    avcodec_free_context(&s.decoder);
    alarm(0);
}

static int watch_parent(pid_t expected)
{
    return expected>1 && !prctl(PR_SET_PDEATHSIG,SIGKILL) && getppid()==expected;
}

int main(void)
{
    if(!geteuid() || !getegid() || !watch_parent(getppid()))return 1;
    struct rlimit no_core={0,0};
    setrlimit(RLIMIT_CORE,&no_core);
    av_log_set_level(AV_LOG_QUIET);
    signal(SIGPIPE,SIG_IGN);
    signal(SIGCHLD,SIG_IGN);
    pid_t owner=getpid(),pids[SC_TV_STREAMS]={0};
    int tv=webscan_open(),channels[SC_TV_STREAMS];
    int count=tv?SC_TV_STREAMS:SC_NORMAL_STREAMS;
    for(int i=0;i<SC_TV_STREAMS;i++)channels[i]=-1;
    atexit(webscan_close);
    for(;;){
        if(tv && webscan_wait(channels))return 2;
        int fd=accept4(0,NULL,NULL,SOCK_CLOEXEC);
        if(fd<0){if(errno==EINTR)continue;return 2;}
        struct ucred peer;
        socklen_t len=sizeof(peer);
        if(!getsockopt(fd,SOL_SOCKET,SO_PEERCRED,&peer,&len) && peer.uid==geteuid()){
            for(int i=0;i<count;i++){
                if(channels[i]>=0 || (pids[i]>0 && kill(pids[i],0)==0))continue;
                int pair[2]={-1,-1};
                if(tv && socketpair(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC,0,pair))break;
                pid_t child=fork();
                if(!child){
                    close(0);
                    if(tv){
                        webscan_detach();
                        close(pair[0]);
                        for(int j=0;j<count;j++)if(channels[j]>=0)close(channels[j]);
                    }
                    if(watch_parent(owner))decode(fd,pair[1],i>=SC_NORMAL_STREAMS);
                    _exit(0);
                }
                if(tv){
                    close(pair[1]);
                    if(child<0)close(pair[0]);else channels[i]=pair[0];
                }
                pids[i]=child;
                break;
            }
        }
        close(fd);
    }
}

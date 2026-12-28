/* Shared fullscreen MP4 player. Demux ahead on a bounded queue; drive the display
 * from the ALSA clock so neither network reads nor a vblank run on Slint. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <limits.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/time.h>
#include "rkdisplay.h"
#include "rksound.h"

#define US av_gettime_relative
enum { CAP=384, BYTES=12*1024*1024, AUDIO_BYTES=1024*1024, LINE_SIZE=32768 };
struct queue { AVPacket *data[CAP]; unsigned head,n; int bytes,finished; };

#include "dash_io.h"

enum { AHEAD=4 };
typedef struct {
    struct queue video,audio;
    pthread_mutex_t lock;
    pthread_cond_t space;
    pthread_t loader,worker,audio_loader;
    _Atomic int stop,active,initialized,audio_initialized;
    int decoder_done,decoding,loading_audio;
    int64_t startup_deadline,created,ready_at;
    char *url,*audio_url;
    unsigned id;
    int volume,douyin;
    AVFormatContext *fmt,*audio_fmt;
    DashIO io[2];
    int parked,peeked;
    AVCodecContext *dec;
    RkSound *sound;
    int vi,ai;
    double fps;
    AVRational vtb,atb;
    AVFrame *ready_frames[AHEAD];
    unsigned read_pos,ready_count;
    AVPacket *ap;
    AVFrame *frame;
    int64_t first,last,pts,previous_pts,origin,tail,last_progress,observed,tick,pause_start;
    unsigned shown,skipped,late;
    int have,veof,aeof,ended;
} Clip;

static _Atomic int shutdown_requested,live;
static void quit(int sig){(void)sig;shutdown_requested=1;}
static int interrupt(void *p)
{
    Clip *c=p;
    return shutdown_requested || c->stop ||
           ((!c->initialized || (c->audio_url&&!c->audio_initialized)) && US()>c->startup_deadline);
}

/* A DASH audio stream and a video stream may both be index zero. Only the
 * originating context determines which queue gets a packet. Separate byte
 * ceilings prevent a faster CDN connection starving the other track. */
static int full(Clip *c,struct queue *q,int size)
{
    if(q->n>=CAP)return 1;
    if(c->audio_url){
        int audio=q==&c->audio;
        if(q->bytes+size>(audio?AUDIO_BYTES:BYTES-AUDIO_BYTES))return 1;
        return !c->active && (audio ? q->n>=16 : (q->n>=32||q->bytes>=2*1024*1024));
    }
    int bytes=c->video.bytes+c->audio.bytes;
    return bytes+size>BYTES || (!c->active && (c->video.n>=32 || bytes>=2*1024*1024)
                            && (c->audio.n>=12 || c->ai<0));
}

static void reader(Clip *c,int audio_only)
{
    AVFormatContext *fmt=audio_only?c->audio_fmt:c->fmt;
    const int limit=!c->audio_url?BYTES:audio_only?AUDIO_BYTES:BYTES-AUDIO_BYTES;
    int rc=AVERROR_EOF;
    while(!c->stop){
        AVPacket *p=av_packet_alloc();
        if(!p){rc=AVERROR(ENOMEM);break;}
        rc=av_read_frame(fmt,p);
        if(p->size>limit)rc=AVERROR_INVALIDDATA;
        if(rc<0){av_packet_free(&p);break;}
        struct queue *q=NULL;
        if(!audio_only && p->stream_index==c->vi)q=&c->video;
        else if((audio_only||!c->audio_url) && p->stream_index==c->ai)q=&c->audio;
        if(!q||p->size<=0){av_packet_free(&p);continue;}
        pthread_mutex_lock(&c->lock);
        while(!c->stop && full(c,q,p->size))pthread_cond_wait(&c->space,&c->lock);
        if(!c->stop){
            q->bytes+=p->size;
            q->data[(q->head+q->n++)%CAP]=p;
        }else av_packet_free(&p);
        pthread_mutex_unlock(&c->lock);
    }
    pthread_mutex_lock(&c->lock);
    int state=rc==AVERROR_EOF?1:-1;
    if(!audio_only)c->video.finished=state;
    if(audio_only||!c->audio_url)c->audio.finished=state;
    pthread_mutex_unlock(&c->lock);
    return;
}

static AVPacket *take(Clip *c,struct queue *q,int *end)
{
    pthread_mutex_lock(&c->lock);
    AVPacket *p=NULL;
    if(q->n){
        p=q->data[q->head];q->data[q->head]=NULL;
        q->head=(q->head+1)%CAP;q->n--;q->bytes-=p->size;
        pthread_cond_broadcast(&c->space);
    }
    *end=p?0:q->finished;
    pthread_mutex_unlock(&c->lock);
    return p;
}

static enum AVPixelFormat prime(AVCodecContext *ctx,const enum AVPixelFormat *p)
{
    (void)ctx;
    for(;*p!=AV_PIX_FMT_NONE;p++)if(*p==AV_PIX_FMT_DRM_PRIME)return *p;
    return AV_PIX_FMT_NONE;
}

static int open_mp4(Clip *c,const char *url,AVFormatContext **out)
{
    const AVInputFormat *mov=av_find_input_format("mov");
    if(!mov||!(*out=avformat_alloc_context()))return -1;
    (*out)->interrupt_callback.callback=interrupt;
    (*out)->interrupt_callback.opaque=c;
    AVDictionary *opt=NULL;
#ifdef LOCAL_TEST
    av_dict_set(&opt,"protocol_whitelist","file,http,https,tcp,tls",0);
#else
    if(strncmp(url,"https://",8)&&strncmp(url,"http://",7))return -1;
    av_dict_set(&opt,"protocol_whitelist","https,http,tcp,tls",0);
#endif
    av_dict_set(&opt,"enable_drefs","0",0);
    av_dict_set(&opt,"use_absolute_path","0",0);
    av_dict_set(&opt,"tls_verify","1",0);
    av_dict_set(&opt,"ca_file","/etc/ssl/certs/ca-certificates.crt",0);
    av_dict_set(&opt,"rw_timeout","6000000",0);
    av_dict_set(&opt,"referer",c->douyin?"https://www.douyin.com/":"https://www.bilibili.com/",0);
    av_dict_set(&opt,"user_agent","Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",0);
    if(c->audio_url){
        int audio=out==&c->audio_fmt;
        if(dash_io(&c->io[audio],*out,url,audio,opt)<0){
            av_dict_free(&opt);return -2;
        }
    }
    int rc=avformat_open_input(out,url,mov,&opt);
    av_dict_free(&opt);
    if(rc<0)return -2;
    (*out)->max_analyze_duration=500000;
    (*out)->probesize=1024*1024;
    return avformat_find_stream_info(*out,NULL)<0?-2:0;
}

static int init_sound(Clip *c,AVFormatContext *fmt)
{
    c->ai=av_find_best_stream(fmt,AVMEDIA_TYPE_AUDIO,-1,-1,NULL,0);
    if(c->ai<0)return c->audio_url?-8:0;
    c->atb=fmt->streams[c->ai]->time_base;
    c->sound=sound_open(fmt->streams[c->ai],c->volume);
    return c->sound?0:-8;
}

static void *prepare_audio(void *opaque)
{
    Clip *c=opaque;
    int rc=open_mp4(c,c->audio_url,&c->audio_fmt);
    if(!rc)rc=init_sound(c,c->audio_fmt);
    c->audio_initialized=rc<0?rc:1;
    if(!rc&&!c->stop)reader(c,1);
    return NULL;
}

static int init_media(Clip *c)
{
    int rc=open_mp4(c,c->url,&c->fmt);
    if(rc<0)return rc;
    /* N+2 may connect and probe both tracks, but only N+1 may
     * occupy the standby hardware decoder. Promotion is wake-only. */
    pthread_mutex_lock(&c->lock);
    while(c->parked&&!c->stop)pthread_cond_wait(&c->space,&c->lock);
    pthread_mutex_unlock(&c->lock);
    if(c->stop)return -2;
    c->vi=av_find_best_stream(c->fmt,AVMEDIA_TYPE_VIDEO,-1,-1,NULL,0);
    if(c->vi<0)return -3;
    AVStream *v=c->fmt->streams[c->vi];
    const AVCodecParameters *p=v->codecpar;
    c->vtb=v->time_base;
    if((p->codec_id!=AV_CODEC_ID_H264 && p->codec_id!=AV_CODEC_ID_HEVC)||p->width<32||p->width>1920||
       p->height<32||p->height>1920||p->width*p->height>1920*1088||c->vtb.num<=0||c->vtb.den<=0||
       (v->disposition&AV_DISPOSITION_ATTACHED_PIC))return -4;
    AVRational rate=av_guess_frame_rate(c->fmt,v,NULL);
    if(rate.num<=0||rate.den<=0)rate=v->avg_frame_rate;
    if(rate.num>0&&rate.den>0)c->fps=av_q2d(rate);
    const AVCodec *codec=avcodec_find_decoder_by_name(p->codec_id==AV_CODEC_ID_HEVC?"hevc_rkmpp":"h264_rkmpp");
    if(!codec||!(c->dec=avcodec_alloc_context3(codec)))return -5;
    if(avcodec_parameters_to_context(c->dec,p)<0)return -6;
    c->dec->pkt_timebase=c->vtb;
    c->dec->max_pixels=1920*1088;
    c->dec->get_format=prime;
    c->dec->extra_hw_frames=5;
    AVDictionary *opt=NULL;
    av_dict_set(&opt,"afbc","0",0);
    rc=avcodec_open2(c->dec,codec,&opt);
    av_dict_free(&opt);
    if(rc<0)return -7;
    return c->audio_url?0:init_sound(c,c->fmt);
}

static void *decode(void *unused)
{
    Clip *c=unused;
    AVPacket *pkt=NULL;
    int drained=0,status=1;
    while(!c->stop){
        pthread_mutex_lock(&c->lock);
        while(!c->stop && c->ready_count==AHEAD)pthread_cond_wait(&c->space,&c->lock);
        unsigned slot=(c->read_pos+c->ready_count)%AHEAD;
        pthread_mutex_unlock(&c->lock);
        if(c->stop)break;
        AVFrame *f=c->ready_frames[slot];
        int r=avcodec_receive_frame(c->dec,f);
        if(!r){
            pthread_mutex_lock(&c->lock);c->ready_count++;pthread_mutex_unlock(&c->lock);
            continue;
        }
        if(r==AVERROR_EOF)break;
        if(r!=AVERROR(EAGAIN)){status=-11;break;}
        if(drained){av_usleep(750);continue;}
        int end=0;
        if(!pkt)pkt=take(c,&c->video,&end);
        if(!pkt&&!end){av_usleep(1500);continue;}
        if(end<0&&c->audio_url)status=-19;
        r=avcodec_send_packet(c->dec,pkt);
        if(r==AVERROR(EAGAIN)){av_usleep(750);continue;}
        if(r<0){status=-12;break;}
        if(!pkt)drained=1;
        av_packet_free(&pkt);
    }
    av_packet_free(&pkt);
    pthread_mutex_lock(&c->lock);c->decoder_done=status;pthread_mutex_unlock(&c->lock);
    return NULL;
}


/* 0 = made progress, 1 = ended, 2 = awaiting IO/PTS. */
static int step(Clip *c,int dir,int feed)
{
    int progress=0,end=0;
    if(!c->have&&!c->veof){
        pthread_mutex_lock(&c->lock);
        if(c->ready_count){
            av_frame_move_ref(c->frame,c->ready_frames[c->read_pos]);
            c->read_pos=(c->read_pos+1)%AHEAD;c->ready_count--;
            pthread_cond_broadcast(&c->space);
            c->have=progress=1;
        }else c->veof=c->decoder_done;
        pthread_mutex_unlock(&c->lock);
        /* A failed DASH leg must not leave the other connection playing
         * alone until its own EOF. A feed can advance after a visible clip. */
        if(c->veof<0)return c->veof==-19&&feed&&c->shown?1:c->veof;
        if(c->have){
            int64_t t=c->frame->pts!=AV_NOPTS_VALUE?c->frame->pts:c->frame->best_effort_timestamp;
            if(t==AV_NOPTS_VALUE)return -10;
            c->pts=av_rescale_q(t,c->vtb,AV_TIME_BASE_Q);
        }
    }
    if(c->veof&&!c->shown)return -13;
    int64_t now=US(),clock=sound_clock(c->sound);
    /* The BT plugin reports delay in ~90 ms steps. Track phase at the
     * leading edge of each step, then interpolate on the monotonic clock.
     * Do not hold and burst several frames on every ALSA period. */
    if(clock!=AV_NOPTS_VALUE && (c->observed==AV_NOPTS_VALUE||clock>c->observed+5000)){
        int64_t error=now-clock-c->origin;
        if(!c->origin||llabs(error)>300000)c->origin=now-clock;
        else {
            int64_t limit=(now-c->tick)/40;
            int64_t adjust=error/8;
            c->origin+=adjust>limit?limit:adjust<-limit?-limit:adjust;
        }
        c->observed=clock;c->tick=now;
    }
    /* On separate connections, don't keep playing audio alone during a
     * long video stall. A short gap is covered by the existing PCM buffer. */
    int held_for_video=c->audio_url&&!c->have&&!c->veof&&c->shown&&now-c->last>300000;
    if(!c->aeof&&(c->have||c->shown)&&!held_for_video){
        if(!c->ap)c->ap=take(c,&c->audio,&end);
        if(!c->ap&&end){
            if(end<0&&c->audio_url)return feed&&c->shown?1:-19;
            c->aeof=1;
            if(sound_packet(c->sound,NULL)<0)return -14;
        }else if(c->ap&&(sound_wants_packet(c->sound))){
            if(c->ap->pts!=AV_NOPTS_VALUE)
                c->tail=av_rescale_q(c->ap->pts+c->ap->duration,c->atb,AV_TIME_BASE_Q);
            int err=sound_packet(c->sound,c->ap);
            av_packet_free(&c->ap);
            if(err<0)return -15;
            progress=1;
        }
    }
    if(!c->origin&&c->have&&(c->aeof||!c->sound))c->origin=now-c->pts;
    if(c->origin){
        /* Stop extrapolating if the independent audio source is buffering.
         * Let the next valid ALSA timestamp re-establish the clock. */
        if(c->audio_url&&!c->aeof&&clock==AV_NOPTS_VALUE&&now-c->tick>350000)
            c->origin=0;
        else clock=now-c->origin;
    }
    /* On the fixed 59.99 Hz panel, lock 30/60 fps sources to 2/1 refreshes
     * between frames. Avoid alternating 3/1 holds near the vblank boundary.
     * Let PTS correct accumulated drift and non-integral frame rates. */
    int due=!c->shown;
    if(c->have && c->shown && clock!=AV_NOPTS_VALUE){
        int64_t delta=c->pts-c->previous_pts;
        int64_t interval=delta>=15000 && delta<=18000?16668:
                         delta>=32000 && delta<=35000?33336:0;
        int64_t phase=c->last+interval-now;
        due=interval&&c->shown>=2&&llabs(phase-(c->pts-clock))<17500?
            phase<=11500:c->pts<=clock+9500;
    }
    if(c->have&&due){
        if(c->shown&&c->pts<clock-55000){
            c->skipped++;
            av_frame_unref(c->frame);
        }else{
            int width=c->frame->width,height=c->frame->height;
            if((!c->shown ? display_slide(c->frame,dir) : display_frame(c->frame)))return -16;
            if(c->shown>1 && US()-c->last>48000)c->late++;
            c->last=US();
            c->previous_pts=c->pts;
            if(++c->shown==1){
                if(!c->sound)c->origin=c->last-c->pts;
                c->first=c->last;
                printf("stream %u %d %d %.3f %s\n",c->id,width,height,c->fps,c->audio_url?"dash":"mux");
                if(feed)printf("playing %u\n",c->id);else puts("playing");
            }
        }
        c->have=0;progress=1;
    }
    if(c->veof&&c->aeof&&(c->tail==AV_NOPTS_VALUE||clock>=c->tail-1000||US()-c->last>500000))return 1;
    if(progress)c->last_progress=US();
    else if(now-c->last_progress>7000000)return -17;
    return progress?0:2;
}

/* The loader publishes only initialized immutable track parameters. A second
 * item can prepare without acquiring another display or audio device. */
static void *prepare(void *opaque)
{
    Clip *c=opaque;
    if(c->audio_url){
        if(pthread_create(&c->audio_loader,NULL,prepare_audio,c)){c->initialized=-18;return NULL;}
        c->loading_audio=1;
    }
    int rc=init_media(c);
    if(rc<0){c->initialized=rc;return NULL;}
    if(c->stop)return NULL;
    if(pthread_create(&c->worker,NULL,decode,c)){c->initialized=-18;return NULL;}
    c->decoding=1;
    c->initialized=1;
    reader(c,0);
    return NULL;
}

static void destroy(Clip *c)
{
    av_packet_free(&c->ap);
    av_frame_free(&c->frame);
    for(int i=0;i<AHEAD;i++)av_frame_free(&c->ready_frames[i]);
    for(int i=0;i<CAP;i++){
        av_packet_free(&c->video.data[i]);av_packet_free(&c->audio.data[i]);
    }
    sound_close(c->sound);
    avcodec_free_context(&c->dec);
    avformat_close_input(&c->fmt);
    avformat_close_input(&c->audio_fmt);
    dash_close(&c->io[0]);dash_close(&c->io[1]);
    pthread_cond_destroy(&c->space);
    pthread_mutex_destroy(&c->lock);
    free(c->url);free(c);
    live--;
}

static void *reap(void *opaque)
{
    Clip *c=opaque;
    pthread_join(c->loader,NULL);
    if(c->loading_audio)pthread_join(c->audio_loader,NULL);
    if(c->decoding)pthread_join(c->worker,NULL);
    destroy(c);
    return NULL;
}

static void retire(Clip *c)
{
    if(!c)return;
    c->stop=1;
    pthread_mutex_lock(&c->lock);
    pthread_cond_broadcast(&c->space);
    pthread_mutex_unlock(&c->lock);
    pthread_t t;
    if(!pthread_create(&t,NULL,reap,c))pthread_detach(t);
    else reap(c);
}

/* One URL for muxed video. Bilibili may supply a second, tab-delimited
 * audio URL. Both are copied together and never enter argv or diagnostics. */
static int valid_url(const char *url)
{
    if(!*url||strlen(url)>15500)return 0;
    for(const unsigned char *p=(const unsigned char *)url;*p;p++)
        if(*p<=32||*p>=127)return 0;
#ifndef LOCAL_TEST
    if(strncmp(url,"https://",8)&&strncmp(url,"http://",7))return 0;
#endif
    return 1;
}

static Clip *create(const char *url,unsigned id,int douyin,int volume,int parked)
{
    if(live>=4)return NULL; /* bound work on rapid reversals and stalled reads */
    Clip *c=calloc(1,sizeof(*c));
    if(!c)return NULL;
    live++;
    pthread_mutex_init(&c->lock,NULL);
    pthread_cond_init(&c->space,NULL);
    c->created=US();c->startup_deadline=c->created+10000000;
    c->id=id;c->douyin=douyin;c->volume=volume;
    c->peeked=c->parked=parked;
    c->observed=c->tail=AV_NOPTS_VALUE;
    c->url=strdup(url);
    if(!c->url)goto fail;
    c->audio_url=strchr(c->url,'\t');
    if(c->audio_url){
        *c->audio_url++=0;
        if(douyin||!valid_url(c->audio_url))goto fail;
    }
    if(!valid_url(c->url))goto fail;
    for(int i=0;i<AHEAD;i++)if(!(c->ready_frames[i]=av_frame_alloc()))goto fail;
    if(!(c->frame=av_frame_alloc())||pthread_create(&c->loader,NULL,prepare,c))goto fail;
    return c;
fail:
    destroy(c);return NULL;
}

static int same_pair(Clip *c,const char *pair)
{
    if(!c||!c->audio_url)return 0;
    size_t n=strlen(c->url);
    return !strncmp(pair,c->url,n)&&pair[n]=='\t'&&!strcmp(pair+n+1,c->audio_url);
}

static int primed(Clip *c,int swipe)
{
    int init=c->initialized;
    int audio_init=c->audio_url?c->audio_initialized:1;
    if(init<0)return init;
    if(audio_init<0)return audio_init;
    if(!init||!audio_init)return US()-c->created>11000000?-17:0;
    pthread_mutex_lock(&c->lock);
    int ready=c->ready_count>0 && (c->video.finished || US()-c->created>1000000 ||
              (c->ready_count>=2 && (c->ai<0 || c->audio.n>=12)));
    /* For an explicit swipe the first real MPP frame can start the slide.
     * Both readers and the decoder keep filling during the transition.
     * Don't wait for a second frame or the full standby audio watermark,
     * but don't advance an errored or audio-starved stream on this path. */
    if(swipe && c->ready_count && c->decoder_done>=0 && c->video.finished>=0 &&
       c->audio.finished>=0 && (c->ai<0 || c->audio.n>=4))ready=1;
    if(c->audio_url && !c->audio.n)ready=0;
    int no_audio=c->audio_url&&c->audio.finished&&!c->audio.n;
    int failed=c->decoder_done&&!c->ready_count;
    pthread_mutex_unlock(&c->lock);
    if(no_audio)return -8;
    if(failed)return -13;
    return ready?1:US()-c->created>12000000?-17:0;
}

static void stats(Clip *c,int rc)
{
    if(!c)return;
    printf("rkplay status=%d frames=%u skipped=%u long=%u seconds=%.3f\n",
        rc,c->shown,c->skipped,c->late,(c->last-c->first)/1e6);
}

static int activate(Clip *c,Clip *old)
{
    if(sound_activate(c->sound,old?old->sound:NULL)<0)return -8;
    c->aeof=!c->sound;
    c->active=1;
    pthread_mutex_lock(&c->lock);
    pthread_cond_broadcast(&c->space);
    pthread_mutex_unlock(&c->lock);
    c->last_progress=US();
    return 0;
}

static void pause_clip(Clip *c)
{
    if(!c||c->ended)return;
    int64_t t=US();
    if(c->pause_start){
        int64_t delay=t-c->pause_start;
        if(c->origin)c->origin+=delay;
        c->last+=delay;c->last_progress=t;c->tick=t;
        c->pause_start=0;
        sound_pause(c->sound,0);
    }else{
        c->pause_start=t;
        sound_pause(c->sound,1);
    }
    display_hint(c->pause_start?1:0);
    printf("paused %d\n",!!c->pause_start);
}

/* Never wait for a partial URL on the presentation thread. The foreground
 * owner sends newline-delimited commands over a private stdin pipe. */
static int command(char **line)
{
    static char buf[LINE_SIZE],msg[LINE_SIZE];
    static size_t used;
    char *nl=memchr(buf,'\n',used);
    if(!nl){
        if(used==sizeof(buf))return -1;
        ssize_t n=read(STDIN_FILENO,buf+used,sizeof(buf)-used);
        if(n<0&&(errno==EAGAIN||errno==EINTR))return 0;
        if(n<=0)return -1;
        used+=n;nl=memchr(buf,'\n',used);
        if(!nl)return 0;
    }
    size_t len=nl-buf;
    if(len>=sizeof(msg)||memchr(buf,0,len))return -1;
    memcpy(msg,buf,len);msg[len]=0;
    used-=len+1;memmove(buf,nl+1,used);
    *line=msg;
    return 1;
}

static int run(int feed,int volume)
{
    Clip *front=NULL,*next=NULL,*peek=NULL;
    int wanted=0,dir=0,rc=0,swipe=0,warm=0,show_wait=0;
    int64_t hint_until=0,request=0;
    if(feed){
        if(fcntl(0,F_SETFL,fcntl(0,F_GETFL)|O_NONBLOCK)<0)return -2;
    }else{
        char url[LINE_SIZE];
        if(!fgets(url,sizeof(url),stdin)||!strchr(url,'\n'))return -2;
        url[strcspn(url,"\r\n")]=0;
        next=create(url,1,0,volume,0);
        if(!next)return -18;
        wanted=1;
    }
    while(!shutdown_requested){
        if(feed){
            char *line=NULL;
            int got=command(&line);
            if(got<0||(got&&!strcmp(line,"quit")))break;
            if(got){
                hint_until=0;
                if(!strcmp(line,"toggle"))pause_clip(front);
                else if(!strcmp(line,"edge")){
                    display_hint(3);hint_until=US()+550000;
                }else if(!strcmp(line,"wait"))display_hint(2);
                else if(!strcmp(line,"cancel")){
                    if(wanted){retire(next);next=NULL;wanted=0;}
                    display_hint(front&&front->pause_start?1:0);
                }else{
                    unsigned id;
                    int direction,dy,offset=0;
                    if(sscanf(line,"%*s %u %d %d %n",&id,&direction,&dy,&offset)==3&&offset&&line[offset]){
                        int play=!strncmp(line,"play ",5);
                        if(!strncmp(line,"peek ",5)){
                            /* The speculative slot is expendable. Never queue a
                             * third MPP decoder, a second output, or retry work. */
                            if(!dy&&direction==1&&strchr(line+offset,'\t')&&!same_pair(next,line+offset)&&
                               !same_pair(front,line+offset)&&!same_pair(peek,line+offset)){
                                retire(peek);peek=NULL;
                                if(live<3)peek=create(line+offset,id,0,volume,1);
                            }
                        }else if(play||(!wanted&&!strncmp(line,"warm ",5))){
                            if(play){
                                request=US();
                                warm=next&&next->id==id&&!wanted?(next->ready_at?2:1):0;
                                swipe=front&&front->shown&&!front->ended&&(direction==1||direction==-1);
                            }
                            if(next&&next->id!=id){retire(next);next=NULL;}
                            if(!next&&peek){
                                if(!dy&&same_pair(peek,line+offset)&&peek->initialized>=0&&
                                   peek->audio_initialized>=0&&US()-peek->created<8000000){
                                    next=peek;peek=NULL;
                                    next->id=id;
                                    pthread_mutex_lock(&next->lock);
                                    next->parked=0;pthread_cond_broadcast(&next->space);
                                    pthread_mutex_unlock(&next->lock);
                                }else{retire(peek);peek=NULL;}
                            }
                            if(!next)next=create(line+offset,id,dy,volume,0);
                            if(!next){printf("fail %u -18\n",id);wanted=0;}
                            else if(play){
                                dir=direction;wanted=1;show_wait=!next->ready_at;
                            }
                        }
                    }
                }
                continue;
            }
        }
        if(peek&&(peek->initialized<0||peek->audio_initialized<0||US()-peek->created>=8000000)){
            retire(peek);peek=NULL;
        }
        if(hint_until&&US()>=hint_until){
            display_hint(front&&front->pause_start?1:0);hint_until=0;
        }
        if(next&&!next->ready_at){
            int state=primed(next,wanted&&swipe);
            if(state<0){
                if(!feed){rc=state;break;}
                printf("fail %u %d\n",next->id,state);
                retire(next);next=NULL;wanted=0;
            }else if(state){
                next->ready_at=US();
                if(feed)printf("ready %u\n",next->id);
            }else if(wanted&&show_wait){
                /* A hint commit blocks for a vblank. Check readiness first. */
                display_hint(2);show_wait=0;
            }
        }
        if(wanted&&next&&next->ready_at){
            if(feed&&next->audio_url)printf("prefix %u video=%d audio=%d peek=%d\n",
                next->id,next->io[0].hit,next->io[1].hit,next->peeked);
            if(feed)printf("prep %u dir=%d warm=%d ready_ms=%lld wait_ms=%lld\n",
                next->id,dir,warm,(long long)((next->ready_at-next->created)/1000),
                (long long)(next->ready_at>request?(next->ready_at-request)/1000:0));
            display_hint(0);
            int err=activate(next,front);
            if(err){rc=err;break;}
            if(front)stats(front,0);
            Clip *old=front;
            front=next;next=NULL;wanted=0;
            int r=step(front,dir,feed);
            if(feed&&front->shown)printf("switch %u %lld\n",front->id,(long long)((US()-request)/1000));
            retire(old);
            if(r<0){rc=r;break;}
        }
        if(!front||front->ended||front->pause_start){
            if(feed){struct pollfd p={.fd=0,.events=POLLIN};poll(&p,1,next&&!next->ready_at?4:20);}
            else av_usleep(3000);
            continue;
        }
        int r=step(front,dir,feed);
        if(r==1||r<0){
            if(!feed||r<0){rc=r<0?r:0;break;}
            front->ended=1;
            printf("ended %u\n",front->id);
        }else if(r==2)av_usleep(front->have?1400:700);
    }
    stats(front,rc);
    display_hint(0);
    display_close();
    retire(front);retire(next);retire(peek);
    for(int i=0;live&&i<100;i++)av_usleep(3000);
    return rc;
}

static int desktop_brightness(void)
{
    const char *s=getenv("SLINT_BRIGHTNESS");
    if(!s||!*s)return 100;
    char *end;
    long value=strtol(s,&end,10);
    return *end||value<20||value>100 ? 100 : (int)value;
}

int main(int argc,char **argv)
{
    if((argc!=2&&argc!=3)||geteuid()==0)return 2;
    signal(SIGINT,quit);signal(SIGTERM,quit);signal(SIGPIPE,SIG_IGN);
    av_log_set_level(AV_LOG_QUIET);
    setvbuf(stdout,NULL,_IOLBF,0);
    if(display_open(desktop_brightness()))return 9;
    int rc=run(argc==3&&!strcmp(argv[2],"feed"),atoi(argv[1]));
    return rc<0?-rc:0;
}

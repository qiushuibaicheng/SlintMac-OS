/* Shared fullscreen player. Demux ahead on a bounded queue; drive the display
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
#include <libavutil/opt.h>
#include <libavutil/time.h>
#include "rkdisplay.h"
#include "rksound.h"

#define US av_gettime_relative
#define BROWSER_UA "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
enum { CAP=384, BYTES=12*1024*1024, AUDIO_BYTES=1024*1024, LINE_SIZE=32768 };
struct queue { AVPacket *data[CAP]; unsigned head,n; int bytes,finished; };

#include "dash_io.h"

enum { AHEAD=4, CCTV=2 };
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
    int volume,source;
    AVFormatContext *fmt,*audio_fmt;
    AVIOContext *playlist;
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
    /* Absolute stream timestamps for demux/decode, relative ms for the HUD.
     * A seek builds a fresh standby clip. The playing queues remain intact. */
    int64_t seek_us,start_us,duration_ms;
    int64_t first,last,pts,previous_pts,origin,tail,last_progress,observed,tick,pause_start;
    unsigned shown,skipped,late;
    int have,veof,aeof,ended,fault;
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
    int rc=AVERROR_EOF,preroll=c->seek_us!=AV_NOPTS_VALUE;
    while(!c->stop){
        AVPacket *p=av_packet_alloc();
        if(!p){rc=AVERROR(ENOMEM);break;}
        rc=av_read_frame(fmt,p);
        /* MOV can hand us the final, partial AAC sample as a successful
         * read after a broken Range response. Never decode that fragment. */
        if(p->size>limit || (c->audio_url && (p->flags&AV_PKT_FLAG_CORRUPT)))
            rc=AVERROR_INVALIDDATA;
        if(rc<0){av_packet_free(&p);break;}
        struct queue *q=NULL;
        if(!audio_only && p->stream_index==c->vi)q=&c->video;
        else if((audio_only||!c->audio_url) && p->stream_index==c->ai)q=&c->audio;
        if(!q||p->size<=0){av_packet_free(&p);continue;}
        /* In a muxed stream the video key frame can precede the target by
         * several seconds. Don't fill the AAC queue with that pre-roll. */
        if(preroll&&q==&c->audio&&p->pts!=AV_NOPTS_VALUE){
            if(av_rescale_q(p->pts,c->atb,AV_TIME_BASE_Q)<c->seek_us-24000){
                av_packet_free(&p);continue;
            }
            preroll=0;
        }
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

/* The source resolver supplies one verified public media playlist. Apply
 * the same boundaries to every child fetch. HLS does not automatically
 * propagate all the TLS options from the manifest to each segment. */
static int cctv_url(const char *url,const char *ext)
{
    static const char *const hosts[]={"https://hls.cntv.cdn20.com/","https://hls.cntv.lxdns.com/",
                                      "https://newcntv.qcloudcdn.com/"};
    const char *path=NULL;
    for(size_t i=0;url&&i<sizeof(hosts)/sizeof(*hosts);i++)
        if(!strncmp(url,hosts[i],strlen(hosts[i]))){path=url+strlen(hosts[i]);break;}
    if(!path)return 0;
    size_t n=strcspn(path,"?"),len=strlen(ext);
    if(strlen(url)>4096||n<=len||memcmp(path+n-len,ext,len)||
       strspn(path,"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-")!=n||
       memmem(path,n,"..",2))return 0;
    for(const unsigned char *p=(const unsigned char *)path;*p;p++)
        if(*p<=32||*p>=127||*p=='#'||*p=='\\')return 0;
    return 1;
}

static int cctv_https(AVFormatContext *fmt,AVIOContext **pb,const char *url,
                      const char *ext,AVDictionary **options)
{
    if(!cctv_url(url,ext))return AVERROR(EACCES);
    if(av_dict_set(options,"protocol_whitelist","https,tls,tcp",0)<0||
       av_dict_set(options,"tls_verify","1",0)<0||
       av_dict_set(options,"ca_file","/etc/ssl/certs/ca-certificates.crt",0)<0||
       av_dict_set(options,"rw_timeout","6000000",0)<0||
       av_dict_set(options,"referer","https://tv.cctv.com/",0)<0||
       av_dict_set(options,"user_agent",BROWSER_UA,0)<0)
        return AVERROR(ENOMEM);
    int rc=avio_open2(pb,url,AVIO_FLAG_READ,&fmt->interrupt_callback,options);
    if(rc<0)return rc;
    uint8_t *location=NULL;
    if(av_opt_get(*pb,"location",AV_OPT_SEARCH_CHILDREN,&location)<0||
       !cctv_url((const char *)location,ext)){
        avio_closep(pb);rc=AVERROR(EACCES);
    }
    av_free(location);
    return rc;
}

static int cctv_segment(AVFormatContext *fmt,AVIOContext **pb,const char *url,
                        int flags,AVDictionary **options)
{
    if(flags!=AVIO_FLAG_READ)return AVERROR(EACCES);
    return cctv_https(fmt,pb,url,".ts",options);
}

static int open_cctv(Clip *c,AVFormatContext *fmt)
{
    /* Inspect the exact bounded bytes the demuxer will parse. Restricting
     * protocols alone does not reject all HLS key tags. */
    enum { LIMIT=1024*1024 };
    AVIOContext *wire=NULL;
    AVDictionary *opts=NULL;
    int rc=cctv_https(fmt,&wire,c->url,".m3u8",&opts);
    av_dict_free(&opts);
    if(rc<0)return -2;
    uint8_t *data=av_malloc(LIMIT+1);
    int n=data?avio_read(wire,data,LIMIT+1):-1;
    avio_closep(&wire);
    if(n<8||n>LIMIT||memchr(data,0,n)||memcmp(data,"#EXTM3U",7))goto invalid;
    data[n]=0;
    const char *text=(const char *)data;
    const char *end=strstr(text,"\n#EXT-X-ENDLIST");
    if(!end)goto invalid;
    end+=strlen("\n#EXT-X-ENDLIST");
    if(end[strspn(end,"\r\n")]||
       strstr(text,"#EXT-X-KEY:")||
       strstr(text,"#EXT-X-SESSION-KEY:")||strstr(text,"#EXT-X-MAP:")||
       strstr(text,"#EXT-X-STREAM-INF:")||strstr(text,"#EXT-X-MEDIA:"))goto invalid;
    c->playlist=avio_alloc_context(data,n,0,NULL,NULL,NULL,NULL);
    if(!c->playlist)goto invalid;
    fmt->flags|=AVFMT_FLAG_CUSTOM_IO;
    fmt->pb=c->playlist;
    fmt->io_open=cctv_segment;
    return 0;
invalid:
    av_free(data);
    return -2;
}

static int open_media(Clip *c,const char *url,AVFormatContext **out)
{
    int hls=c->source==CCTV;
    const AVInputFormat *format=av_find_input_format(hls?"hls":"mov");
    if(!format||!(*out=avformat_alloc_context()))return -1;
    (*out)->interrupt_callback.callback=interrupt;
    (*out)->interrupt_callback.opaque=c;
    AVDictionary *opt=NULL;
    if(hls){
        if(open_cctv(c,*out))return -2;
        if(av_dict_set(&opt,"protocol_whitelist","https,tls,tcp",0)<0||
           av_dict_set(&opt,"format_whitelist","hls,mpegts",0)<0||
           av_dict_set(&opt,"allowed_extensions","ts,m3u8",0)<0||
           av_dict_set(&opt,"allowed_segment_extensions","ts",0)<0||
           av_dict_set(&opt,"http_persistent","0",0)<0||
           av_dict_set(&opt,"seg_max_retry","1",0)<0){
            av_dict_free(&opt);return -2;
        }
    }else{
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
        av_dict_set(&opt,"referer",c->source?"https://www.douyin.com/":"https://www.bilibili.com/",0);
        av_dict_set(&opt,"user_agent",BROWSER_UA,0);
        if(c->audio_url){
            int audio=out==&c->audio_fmt;
            if(dash_io(&c->io[audio],*out,url,audio,opt)<0){
                av_dict_free(&opt);return -2;
            }
        }
    }
    int rc=avformat_open_input(out,url,format,&opt);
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

static int seek_track(Clip *c,AVFormatContext *fmt,int track)
{
    if(c->seek_us==AV_NOPTS_VALUE)return 0;
    AVStream *s=fmt->streams[track];
    /* HLS locates the segment using its first DTS. MPEG-TS may start well
     * above zero, with a DTS earlier than the first visible PTS. Seek a
     * little earlier at boundaries and still trim to the original PTS. */
    int64_t target=c->seek_us;
    if(c->source==CCTV){
        if(target<INT64_MIN+250000||target-250000<=c->start_us)return 0;
        target-=250000;
    }
    int64_t t=av_rescale_q(target,AV_TIME_BASE_Q,s->time_base);
    if(t<=(s->start_time!=AV_NOPTS_VALUE?s->start_time:0))return 0;
    return av_seek_frame(fmt,track,t,AVSEEK_FLAG_BACKWARD)<0?-20:0;
}

static void *prepare_audio(void *opaque)
{
    Clip *c=opaque;
    int rc=open_media(c,c->audio_url,&c->audio_fmt);
    if(!rc)rc=init_sound(c,c->audio_fmt);
    if(!rc)rc=seek_track(c,c->audio_fmt,c->ai);
    c->audio_initialized=rc<0?rc:1;
    if(!rc&&!c->stop)reader(c,1);
    return NULL;
}

static int init_media(Clip *c)
{
    int rc=open_media(c,c->url,&c->fmt);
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
    if((p->codec_id!=AV_CODEC_ID_H264 && p->codec_id!=AV_CODEC_ID_HEVC)||
       !video_size_ok(p->width,p->height)||c->vtb.num<=0||c->vtb.den<=0||
       (v->disposition&AV_DISPOSITION_ATTACHED_PIC))return -4;
    c->start_us=v->start_time!=AV_NOPTS_VALUE?av_rescale_q(v->start_time,c->vtb,AV_TIME_BASE_Q):
                c->fmt->start_time!=AV_NOPTS_VALUE?c->fmt->start_time:0;
    int64_t length=v->duration>0?av_rescale_q(v->duration,c->vtb,AV_TIME_BASE_Q):c->fmt->duration;
    if(c->source==CCTV)length=c->fmt->duration;
    if(length>0)c->duration_ms=length/1000;
    if((rc=seek_track(c,c->fmt,c->vi)))return rc;
    AVRational rate=av_guess_frame_rate(c->fmt,v,NULL);
    if(rate.num<=0||rate.den<=0)rate=v->avg_frame_rate;
    if(rate.num>0&&rate.den>0)c->fps=av_q2d(rate);
    const AVCodec *codec=avcodec_find_decoder_by_name(p->codec_id==AV_CODEC_ID_HEVC?"hevc_rkmpp":"h264_rkmpp");
    if(!codec||!(c->dec=avcodec_alloc_context3(codec)))return -5;
    if(avcodec_parameters_to_context(c->dec,p)<0)return -6;
    c->dec->pkt_timebase=c->vtb;
    c->dec->max_pixels=VIDEO_PIXELS;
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
    int drained=0,status=1,preroll=c->seek_us!=AV_NOPTS_VALUE;
    while(!c->stop){
        pthread_mutex_lock(&c->lock);
        while(!c->stop && c->ready_count==AHEAD)pthread_cond_wait(&c->space,&c->lock);
        unsigned slot=(c->read_pos+c->ready_count)%AHEAD;
        pthread_mutex_unlock(&c->lock);
        if(c->stop)break;
        AVFrame *f=c->ready_frames[slot];
        int r=avcodec_receive_frame(c->dec,f);
        if(!r){
            if(preroll){
                int64_t t=f->pts!=AV_NOPTS_VALUE?f->pts:f->best_effort_timestamp;
                if(t==AV_NOPTS_VALUE){status=-10;break;}
                if(av_rescale_q(t,c->vtb,AV_TIME_BASE_Q)<c->seek_us-1000){
                    av_frame_unref(f);continue;
                }
                preroll=0;
            }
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


/* Keep a failed DASH item local to this feed slot. Device errors must
 * still stop playback, especially if a private audio sink disconnected. */
static int stream_fault(Clip *c,int feed,int error)
{
    if(!feed||!c->audio_url||!c->shown)return error;
    c->fault=error;
    printf("stream_fault %u %d\n",c->id,error);
    return 1;
}

/* 0 = made progress, 1 = ended, 2 = awaiting IO/PTS. */
static int step(Clip *c,int dir,int feed)
{
    /* A pending seek/drag can defer the end notification for many ticks. */
    if(c->fault)return 1;
    int progress=0,end=0;
    int locating=c->seek_us!=AV_NOPTS_VALUE&&!c->shown;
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
        if(c->veof<0)return c->veof==-19?stream_fault(c,feed,-19):c->veof;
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
    if(!locating&&!c->aeof&&(c->have||c->shown)&&!held_for_video){
        if(!c->ap)c->ap=take(c,&c->audio,&end);
        if(!c->ap&&end){
            if(end<0&&c->audio_url)return stream_fault(c,feed,-19);
            c->aeof=1;
            if(sound_packet(c->sound,NULL)<0)return -14;
        }else if(c->ap&&(sound_wants_packet(c->sound))){
            if(c->ap->pts!=AV_NOPTS_VALUE)
                c->tail=av_rescale_q(c->ap->pts+c->ap->duration,c->atb,AV_TIME_BASE_Q);
            int err=sound_packet(c->sound,c->ap);
            if(err<0)printf("audio_fail %u %d %d %d\n",c->id,err,c->ap->flags,c->ap->size);
            av_packet_free(&c->ap);
            if(err==AVERROR_INVALIDDATA)return stream_fault(c,feed,-15);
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
            if((!c->shown&&!locating ? display_slide(c->frame,dir) : display_frame(c->frame)))return -16;
            if(c->shown>1 && US()-c->last>48000)c->late++;
            c->last=US();
            c->previous_pts=c->pts;
            if(++c->shown==1){
                if(!c->sound)c->origin=c->last-c->pts;
                c->first=c->last;
                if(!locating){
                    printf("stream %u %d %d %.3f %s\n",c->id,width,height,c->fps,c->audio_url?"dash":"mux");
                    if(feed)printf("playing %u\n",c->id);else puts("playing");
                }
            }
        }
        c->have=0;progress=1;
    }
    if(c->veof&&c->aeof&&(c->tail==AV_NOPTS_VALUE||clock>=c->tail-1000||US()-c->last>500000))return 1;
    if(progress)c->last_progress=US();
    else if(now-c->last_progress>7000000)return stream_fault(c,feed,-17);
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
    if(c->playlist){
        av_freep(&c->playlist->buffer);
        avio_context_free(&c->playlist);
    }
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

static Clip *create(const char *url,unsigned id,int source,int volume,int parked,int64_t seek_us)
{
    if(live>=4)return NULL; /* bound work on rapid reversals and stalled reads */
    Clip *c=calloc(1,sizeof(*c));
    if(!c)return NULL;
    live++;
    pthread_mutex_init(&c->lock,NULL);
    pthread_cond_init(&c->space,NULL);
    c->created=US();c->startup_deadline=c->created+10000000;
    c->id=id;c->source=source;c->volume=volume;c->seek_us=seek_us;
    c->peeked=c->parked=parked;
    c->observed=c->tail=AV_NOPTS_VALUE;
    c->url=strdup(url);
    if(!c->url)goto fail;
    c->audio_url=strchr(c->url,'\t');
    if(c->audio_url){
        *c->audio_url++=0;
        if(source||!valid_url(c->audio_url))goto fail;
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
    /* A finished video read can make the generic warm-up condition true
     * even when the seek has neither a usable audio packet nor a clean
     * read. Don't replace working playback with that candidate. */
    int seeking=c->seek_us!=AV_NOPTS_VALUE;
    int need_audio=c->audio_url||(seeking&&c->ai>=0);
    if(need_audio&&!c->audio.n)ready=0;
    int no_audio=need_audio&&c->audio.finished&&!c->audio.n;
    int read_error=(seeking||c->audio_url)&&(c->decoder_done<0||c->video.finished<0||c->audio.finished<0);
    int failed=c->decoder_done&&!c->ready_count;
    pthread_mutex_unlock(&c->lock);
    if(read_error)return -19;
    if(no_audio)return -8;
    if(failed)return -13;
    return ready?1:US()-c->created>12000000?-17:0;
}

static void stats(Clip *c,int rc)
{
    if(!c)return;
    printf("rkplay status=%d frames=%u skipped=%u long=%u seconds=%.3f\n",
        rc?rc:c->fault,c->shown,c->skipped,c->late,(c->last-c->first)/1e6);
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

/* The preview and the active seek are independent. Motion never opens
 * another stream. Only the final release or a skip can use the standby
 * decoder. Keep the warm request so a seek doesn't cost the next swipe. */
struct timeline {
    int dragging,pending;
    int64_t anchor,preview,target,until,refresh,requested;
    Clip *candidate;
    char warm[LINE_SIZE];
    unsigned warm_id;
    int warm_dy;
};

static int64_t bound_ms(Clip *c,int64_t ms)
{
    return ms<0?0:c->duration_ms&&ms>c->duration_ms?c->duration_ms:ms;
}

static int64_t position(Clip *c)
{
    return bound_ms(c,c->previous_pts/1000-c->start_us/1000);
}

static void report_position(Clip *c)
{
    printf("position %u %lld %lld\n",c->id,(long long)position(c),(long long)c->duration_ms);
}

static void dismiss(struct timeline *h,Clip *c)
{
    if(h->until){
        display_progress(-1,0,0);
        if(c&&c->pause_start)display_hint(1);
    }
    h->until=h->refresh=h->dragging=0;
}

static void cancel_seek(struct timeline *h,Clip *c)
{
    retire(h->candidate);h->candidate=NULL;h->pending=0;
    dismiss(h,c);
}

static void pair_url(char *dest,Clip *c)
{
    /* create() already bounded each validated track to 15500 bytes. */
    snprintf(dest,LINE_SIZE,"%s%s%s",c->url,c->audio_url?"\t":"",c->audio_url?c->audio_url:"");
}

static int number(const char *line,const char *prefix,long low,long high,int *value)
{
    size_t len=strlen(prefix);
    if(strncmp(line,prefix,len))return 0;
    char *end;
    errno=0;
    long n=strtol(line+len,&end,10);
    if(errno||end==line+len||*end||n<low||n>high)return 0;
    *value=(int)n;
    return 1;
}

static int timeline_command(struct timeline *h,Clip *c,const char *line)
{
    if(!c||!c->shown||c->ended)return 0;
    if(!strcmp(line,"cancel_seek")){cancel_seek(h,c);return 1;}
    int value=0;
    int absolute=number(line,"seek ",0,1000,&value);
    int skip=number(line,"skip ",-86400,86400,&value);
    int drag=number(line,"drag ",-100000,100000,&value);
    int scrub=number(line,"scrub ",0,1000,&value);
    int drop=!strcmp(line,"drop");
    if(!absolute&&!skip&&!scrub&&!drag&&!drop&&strcmp(line,"progress"))return 0;
    if(drop&&!h->dragging)return 1;
    int64_t now=US(),pos=h->pending?h->target:position(c);
    if(c->duration_ms&&(drag||scrub)){
        if(!h->dragging)h->anchor=pos;
        h->dragging=1;
        h->preview=bound_ms(c,(drag?h->anchor:0)+av_rescale(value,c->duration_ms,1000));
    }else if(c->duration_ms&&(absolute||skip||drop)){
        h->target=bound_ms(c,drop?h->preview:skip?pos+1000LL*value:
                           av_rescale(value,c->duration_ms,1000));
        /* End-of-stream is not a decodable frame. Leave room for the last
         * video frame and an AAC packet even on a slightly shorter track. */
        if(h->target>c->duration_ms-150)h->target=FFMAX(0,c->duration_ms-150);
        retire(h->candidate);h->candidate=NULL;
        h->dragging=0;h->pending=1;h->requested=now;
    }else report_position(c);
    h->until=now+(h->dragging?10000000:2400000);
    h->refresh=0;
    return 1;
}

static void update_hud(struct timeline *h,Clip *c)
{
    if(!h->until||!c)return;
    int64_t now=US();
    if(!h->pending&&now>=h->until){dismiss(h,c);return;}
    if(now<h->refresh)return;
    int64_t pos=h->dragging?h->preview:h->pending?h->target:position(c);
    display_progress(pos,c->duration_ms,h->dragging);
    h->refresh=h->dragging||h->pending||c->pause_start?INT64_MAX:now+250000;
}

static int prepare_seek(struct timeline *h,Clip **current,Clip **next,Clip **peek)
{
    Clip *old=*current;
    if(*next){
        pair_url(h->warm,*next);h->warm_id=(*next)->id;h->warm_dy=(*next)->source;
        retire(*next);*next=NULL;
    }
    if(*peek){retire(*peek);*peek=NULL;}
    int result=0;
    if(!h->candidate){
        /* Coalesce a burst of remote-control skips. The loader and MPP
         * worker run asynchronously; the command loop is still responsive. */
        if(US()-h->requested<50000)return 0;
        if(live>=4&&US()-h->requested<1000000)return 0;
        char url[LINE_SIZE];pair_url(url,old);
        int64_t offset=h->target*1000;
        if(old->start_us>INT64_MAX-offset||old->start_us<INT64_MIN+24000)result=-20;
        else {
            h->candidate=create(url,old->id,old->source,old->volume,0,old->start_us+offset);
            if(!h->candidate)result=-18;
        }
    }
    Clip *s=h->candidate;
    if(s){
        result=primed(s,1);
        if(!result)return 0;
        if(result>0){
            /* Commit a real decoded frame before moving the one PCM route.
             * The first seek step never queues audio, including when paused. */
            if(!!s->sound!=!!old->sound)result=-8;
            else {
                s->last_progress=US();
                result=step(s,0,1);
                if(result>=0)result=s->shown?activate(s,old):-13;
                /* Only loss of the selected PCM itself can make rollback
                 * impossible. Never run the old audio path with a null PCM. */
                if(result==-8&&old->sound&&sound_activate(old->sound,s->sound)<0)return -8;
            }
        }
    }
    if(result<0){
        printf("seek_failed %u %d\n",old->id,result);
        retire(s);
    }else{
        if(old->pause_start)s->pause_start=US();
        stats(old,0);
        *current=s;retire(old);
    }
    h->candidate=NULL;h->pending=0;
    report_position(*current);
    if(!h->dragging)h->until=US()+2400000;
    h->refresh=0;
    return 0;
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
    struct timeline hud={0};
    int wanted=0,dir=0,rc=0,swipe=0,warm=0,show_wait=0;
    int64_t hint_until=0,request=0;
    if(feed){
        if(fcntl(0,F_SETFL,fcntl(0,F_GETFL)|O_NONBLOCK)<0)return -2;
    }else{
        char url[LINE_SIZE];
        if(!fgets(url,sizeof(url),stdin)||!strchr(url,'\n'))return -2;
        url[strcspn(url,"\r\n")]=0;
        next=create(url,1,0,volume,0,AV_NOPTS_VALUE);
        if(!next)return -18;
        wanted=1;
    }
    while(!shutdown_requested){
        if(feed){
            char *line=NULL;
            int got=command(&line);
            if(got<0||(got&&!strcmp(line,"quit")))break;
            if(got){
                if(!wanted&&timeline_command(&hud,front,line))continue;
                hint_until=0;
                if(!strcmp(line,"toggle")){
                    dismiss(&hud,front);
                    pause_clip(front);
                }
                else if(!strcmp(line,"edge")){
                    cancel_seek(&hud,front);
                    display_hint(3);hint_until=US()+550000;
                }else if(!strcmp(line,"wait")){
                    cancel_seek(&hud,front);
                    display_hint(2);
                }
                else if(!strcmp(line,"cancel")){
                    cancel_seek(&hud,front);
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
                            if(!hud.pending&&!dy&&direction==1&&strchr(line+offset,'\t')&&!same_pair(next,line+offset)&&
                               !same_pair(front,line+offset)&&!same_pair(peek,line+offset)){
                                retire(peek);peek=NULL;
                                if(live<3)peek=create(line+offset,id,0,volume,1,AV_NOPTS_VALUE);
                            }
                        }else if(play||(!wanted&&!strncmp(line,"warm ",5))){
                            if(hud.pending&&!play){
                                strcpy(hud.warm,line+offset);
                                hud.warm_id=id;hud.warm_dy=dy;
                                continue;
                            }
                            hud.warm[0]=0;
                            if(play){
                                cancel_seek(&hud,front);
                                request=US();
                                warm=next&&next->id==id&&!wanted?(next->ready_at?2:1):0;
                                swipe=front&&front->shown&&!front->ended&&(direction==1||direction==-1);
                            }
                            if(next&&(next->id!=id||next->source!=dy)){retire(next);next=NULL;}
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
                            if(!next)next=create(line+offset,id,dy,volume,0,AV_NOPTS_VALUE);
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
        if(hud.pending&&(rc=prepare_seek(&hud,&front,&next,&peek))<0)break;
        update_hud(&hud,front);
        if(!hud.pending&&hud.warm[0]&&!next&&live<4){
            next=create(hud.warm,hud.warm_id,hud.warm_dy,volume,0,AV_NOPTS_VALUE);
            if(!next)printf("fail %u -18\n",hud.warm_id);
            hud.warm[0]=0;
        }
        if(peek&&(peek->initialized<0||peek->audio_initialized<0||US()-peek->created>=8000000)){
            retire(peek);peek=NULL;
        }
        if(hint_until&&US()>=hint_until){
            if(!hud.until)display_hint(front&&front->pause_start?1:0);
            hint_until=0;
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
            if(feed&&front->shown)report_position(front);
            retire(old);
            if(r<0){rc=r;break;}
        }
        if(!front||front->ended||front->pause_start){
            if(feed){struct pollfd p={.fd=0,.events=POLLIN};poll(&p,1,hud.pending||(next&&!next->ready_at)?4:20);}
            else av_usleep(3000);
            continue;
        }
        int r=step(front,dir,feed);
        if(r==1||r<0){
            if(r==1&&(hud.pending||hud.dragging)){
                av_usleep(4000);
                continue;
            }
            if(!feed||r<0){rc=r<0?r:0;break;}
            dismiss(&hud,front);
            front->ended=1;
            printf("ended %u\n",front->id);
        }else if(r==2)av_usleep(front->have?1400:700);
    }
    cancel_seek(&hud,front);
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

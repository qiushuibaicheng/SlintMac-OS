#include "rksound.h"

#include <errno.h>
#include <stdlib.h>
#include <libavcodec/avcodec.h>
#include <libavutil/channel_layout.h>
#include <libavutil/mem.h>
#include <libavutil/time.h>
#include <libswresample/swresample.h>

/* Small libasound.so.2 ABI subset for the arm64 runtime image (no alsa-dev).
 * PCM frame counts are native longs, not 32-bit sample counts. */
typedef struct _snd_pcm snd_pcm_t;
typedef long snd_pcm_sframes_t;
typedef unsigned long snd_pcm_uframes_t;
typedef enum { SND_PCM_STREAM_PLAYBACK = 0 } snd_pcm_stream_t;
typedef enum { SND_PCM_ACCESS_RW_INTERLEAVED = 3 } snd_pcm_access_t;
typedef enum { SND_PCM_FORMAT_UNKNOWN = -1, SND_PCM_FORMAT_S16_LE = 2 } snd_pcm_format_t;
typedef enum { SND_PCM_STATE_PREPARED = 2, SND_PCM_STATE_RUNNING = 3 } snd_pcm_state_t;
enum { SND_PCM_NONBLOCK = 1 };
extern int snd_pcm_open(snd_pcm_t **, const char *, snd_pcm_stream_t, int);
extern int snd_pcm_set_params(snd_pcm_t *, snd_pcm_format_t, snd_pcm_access_t,
                              unsigned int, unsigned int, int, unsigned int);
extern snd_pcm_sframes_t snd_pcm_writei(snd_pcm_t *, const void *, snd_pcm_uframes_t);
extern int snd_pcm_wait(snd_pcm_t *, int);
extern int snd_pcm_get_params(snd_pcm_t *, snd_pcm_uframes_t *, snd_pcm_uframes_t *);
extern snd_pcm_sframes_t snd_pcm_avail_update(snd_pcm_t *);
extern int snd_pcm_delay(snd_pcm_t *, snd_pcm_sframes_t *);
extern snd_pcm_state_t snd_pcm_state(snd_pcm_t *);
extern int snd_pcm_prepare(snd_pcm_t *);
extern int snd_pcm_start(snd_pcm_t *);
extern int snd_pcm_pause(snd_pcm_t *, int);
extern int snd_pcm_drop(snd_pcm_t *);
extern int snd_pcm_close(snd_pcm_t *);

struct RkSound {
    AVCodecContext *decoder;
    AVFrame *frame;
    SwrContext *swr;
    snd_pcm_t *pcm;
    int16_t *samples;
    unsigned int capacity;
    int rate, volume, in_rate, in_format, channels, written;
    int64_t tail_us;
    int underruns;
};

void sound_close(RkSound *s)
{
    if (!s)
        return;
    if (s->pcm) {
        snd_pcm_drop(s->pcm);
        snd_pcm_close(s->pcm);
    }
    av_free(s->samples);
    swr_free(&s->swr);
    av_frame_free(&s->frame);
    avcodec_free_context(&s->decoder);
    free(s);
}

RkSound *sound_open(const AVStream *stream, int volume)
{
    if (!stream || !stream->codecpar || stream->codecpar->codec_id != AV_CODEC_ID_AAC ||
        stream->time_base.num <= 0 || stream->time_base.den <= 0)
        return NULL;
    const AVCodec *aac = avcodec_find_decoder(AV_CODEC_ID_AAC);
    if (!aac)
        return NULL;
    RkSound *s = calloc(1, sizeof(*s));
    if (!s)
        return NULL;
    s->tail_us = AV_NOPTS_VALUE;
    s->volume = volume < 0 ? 0 : volume > 100 ? 100 : volume;
    /* Keep one negotiated device rate across clips, even when sources mix
     * 44.1 and 48 kHz. Resample audio once rather than reopening the sink. */
    s->rate = getenv("ALSA_CONFIG_PATH") ? 44100 : 48000;
    s->decoder = avcodec_alloc_context3(aac);
    s->frame = av_frame_alloc();
    if (!s->decoder || !s->frame ||
        avcodec_parameters_to_context(s->decoder, stream->codecpar) < 0)
        goto fail;
    s->decoder->pkt_timebase = stream->time_base;
    s->decoder->thread_count = 1;
    if (avcodec_open2(s->decoder, aac, NULL) < 0)
        goto fail;
    return s;
fail:
    sound_close(s);
    return NULL;
}

/* A standby clip owns a decoder but never opens a second output.
 * Reuse the selected route across swipes when sample rates match. */
int sound_activate(RkSound *s, RkSound *old)
{
    if(old && old->pcm){
        snd_pcm_drop(old->pcm);
        if(s && old->rate==s->rate && snd_pcm_prepare(old->pcm)>=0){
            s->pcm=old->pcm;
            old->pcm=NULL;
            return 0;
        }
        snd_pcm_close(old->pcm);
        old->pcm=NULL;
    }
    if(!s)return 0;
    /* ALSA_CONFIG_PATH defines the selected default. Never try another PCM. */
    if (snd_pcm_open(&s->pcm, "default", SND_PCM_STREAM_PLAYBACK, SND_PCM_NONBLOCK) < 0 ||
        snd_pcm_set_params(s->pcm, SND_PCM_FORMAT_S16_LE, SND_PCM_ACCESS_RW_INTERLEAVED,
                           2, s->rate, 1, 360000) < 0)
        return -1;
    return 0;
}

void sound_pause(RkSound *s,int pause)
{
    if(!s||!s->pcm)return;
    if(snd_pcm_pause(s->pcm,pause)<0){
        if(pause)snd_pcm_drop(s->pcm);
        else snd_pcm_prepare(s->pcm);
    }
}

static int init_converter(RkSound *s, const AVFrame *frame)
{
    AVChannelLayout stereo = AV_CHANNEL_LAYOUT_STEREO;
    s->in_rate = frame->sample_rate;
    s->in_format = frame->format;
    s->channels = frame->ch_layout.nb_channels;
    if (s->in_rate <= 0 || s->channels <= 0 || s->channels > 8)
        return AVERROR_INVALIDDATA;
    AVChannelLayout input = frame->ch_layout;
    if (input.order == AV_CHANNEL_ORDER_UNSPEC)
        av_channel_layout_default(&input, s->channels);
    int ret = swr_alloc_set_opts2(&s->swr, &stereo, AV_SAMPLE_FMT_S16, s->rate,
                                   &input, s->in_format, s->in_rate, 0, NULL);
    return ret < 0 ? ret : swr_init(s->swr);
}

static int write_pcm(RkSound *s, int frames)
{
    if (s->volume != 100)
        for (int i = 0; i < frames * 2; ++i)
            s->samples[i] = (int16_t)(s->samples[i] * s->volume / 100);
    int64_t deadline = av_gettime_relative() + 250000;
    for (int sent = 0; sent < frames;) {
        snd_pcm_sframes_t n = snd_pcm_writei(s->pcm, s->samples + 2 * sent, frames - sent);
        if (n > 0) {
            sent += (int)n;
            s->written = 1;
            continue;
        }
        if(n==-EPIPE && s->underruns++<3 && snd_pcm_prepare(s->pcm)>=0)continue;
        /* Bound backpressure without busy-waiting or reopening on speakers. */
        if (n < 0 && n != -EAGAIN && n != -EINTR)
            return (int)n;
        if (av_gettime_relative() >= deadline)
            return AVERROR(ETIMEDOUT);
        int ret = snd_pcm_wait(s->pcm, 25);
        if (ret==-EPIPE && s->underruns++<3 && snd_pcm_prepare(s->pcm)>=0)continue;
        if (ret < 0 && ret != -EINTR)
            return ret;
    }
    return 0;
}

static int convert(RkSound *s, const AVFrame *f)
{
    if (!s->swr) {
        if (!f)
            return 0;
        int ret = init_converter(s, f);
        if (ret < 0)
            return ret;
    }
    int64_t start = s->tail_us;
    if (f) {
        if (s->in_rate != f->sample_rate || s->in_format != f->format ||
            s->channels != f->ch_layout.nb_channels)
            return AVERROR_INPUT_CHANGED;
        int64_t pts = f->pts != AV_NOPTS_VALUE ? f->pts : f->best_effort_timestamp;
        if (pts != AV_NOPTS_VALUE) {
            int64_t lag = swr_get_delay(s->swr, s->in_rate);
            start = av_rescale_q(pts, s->decoder->pkt_timebase, AV_TIME_BASE_Q)
                    - av_rescale(lag, AV_TIME_BASE, s->in_rate);
        }
    }
    int in = f ? f->nb_samples : 0;
    int limit = swr_get_out_samples(s->swr, in);
    if (limit <= 0)
        return limit;
    if (limit > 65536)
        return AVERROR_INVALIDDATA;
    av_fast_malloc(&s->samples, &s->capacity, (size_t)limit * 2 * sizeof(int16_t));
    if (!s->samples)
        return AVERROR(ENOMEM);
    uint8_t *dst = (uint8_t *)s->samples;
    int frames = swr_convert(s->swr, &dst, limit,
                             f ? (const uint8_t *const *)f->extended_data : NULL, in);
    if (frames <= 0)
        return frames;
    int ret = write_pcm(s, frames);
    if (ret < 0)
        return ret;
    if (start != AV_NOPTS_VALUE)
        s->tail_us = start + av_rescale(frames, AV_TIME_BASE, s->rate);
    return 0;
}

int sound_packet(RkSound *s, const AVPacket *pkt)
{
    if (!s)
        return AVERROR(EINVAL);
    int ret = avcodec_send_packet(s->decoder, pkt);
    if (ret < 0)
        return ret;
    for (;;) {
        ret = avcodec_receive_frame(s->decoder, s->frame);
        if (ret == AVERROR(EAGAIN))
            return 0;
        if (ret == AVERROR_EOF) {
            ret = convert(s, NULL);
            if (!ret && s->written && snd_pcm_state(s->pcm) == SND_PCM_STATE_PREPARED)
                ret = snd_pcm_start(s->pcm);
            return ret;
        }
        if (ret < 0)
            return ret;
        ret = convert(s, s->frame);
        av_frame_unref(s->frame);
        if (ret < 0)
            return ret;
    }
}

int64_t sound_clock(RkSound *s)
{
    snd_pcm_sframes_t delay;
    if (!s || s->tail_us == AV_NOPTS_VALUE ||
        snd_pcm_state(s->pcm) != SND_PCM_STATE_RUNNING ||
        snd_pcm_delay(s->pcm, &delay) < 0 || delay < 0)
        return AV_NOPTS_VALUE;
    return s->tail_us - av_rescale(delay, AV_TIME_BASE, s->rate);
}

int sound_wants_packet(RkSound *s)
{
    snd_pcm_uframes_t cap=0,period=0;
    if(snd_pcm_get_params(s->pcm,&cap,&period)<0)return 1;
    snd_pcm_sframes_t avail=snd_pcm_avail_update(s->pcm);
    if(avail>=0 && (unsigned long)avail<cap/3 && snd_pcm_state(s->pcm)==SND_PCM_STATE_PREPARED)
        snd_pcm_start(s->pcm);
    return avail<0 || (unsigned long)avail>=cap/3;
}

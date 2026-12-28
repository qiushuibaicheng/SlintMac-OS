#define _POSIX_C_SOURCE 200809L
#include "rkdecode.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/avutil.h>
#include <libavutil/hwcontext_drm.h>
#include <libavutil/time.h>

enum { KEEP = 3, WIDTH = 960, HEIGHT = 720 };

struct RkStream {
    AVFormatContext *demux;
    AVCodecContext *decoder;
    AVPacket *packet;
    AVRational rate;
    AVFrame *frames[KEEP];
    int video, slot, pending, packets_in_pass;
    int64_t start, period, shift;
};

static int fail(const char *op, int result)
{
    char reason[AV_ERROR_MAX_STRING_SIZE];
    av_strerror(result, reason, sizeof(reason));
    fprintf(stderr, "rkdecode: %s: %s\n", op, reason);
    return -1;
}

void rk_rate(RkStream *s, uint32_t *num, uint32_t *den)
{
    *num = s->rate.num;
    *den = s->rate.den;
}

void rk_close(RkStream *s)
{
    if (!s)
        return;
    for (int i = 0; i < KEEP; ++i)
        av_frame_free(&s->frames[i]);
    av_packet_free(&s->packet);
    avcodec_free_context(&s->decoder);
    avformat_close_input(&s->demux);
    free(s);
}

static enum AVPixelFormat prime_only(AVCodecContext *ctx, const enum AVPixelFormat *fmt)
{
    (void)ctx;
    for (; *fmt != AV_PIX_FMT_NONE; ++fmt)
        if (*fmt == AV_PIX_FMT_DRM_PRIME)
            return *fmt;
    return AV_PIX_FMT_NONE;
}

static int open_movie(RkStream *s, const char *path)
{
    const char *base = path ? strrchr(path, '/') : NULL;
    const AVInputFormat *mov = av_find_input_format("mov");
    if (!mov || !path || strcmp(base ? base + 1 : path, "anna30.mp4"))
        return AVERROR(EINVAL);
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0)
        return AVERROR(errno);
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_uid != 0 || (st.st_mode & 022)) {
        close(fd);
        return AVERROR(EACCES);
    }
    char url[64];
    snprintf(url, sizeof(url), "/proc/self/fd/%d", fd);
    AVDictionary *opts = NULL;
    av_dict_set(&opts, "protocol_whitelist", "file", 0);
    av_dict_set(&opts, "enable_drefs", "0", 0);
    av_dict_set(&opts, "use_absolute_path", "0", 0);
    int ret = avformat_open_input(&s->demux, url, mov, &opts);
    av_dict_free(&opts);
    close(fd);
    return ret;
}

RkStream *rk_open(const char *path)
{
    RkStream *s = calloc(1, sizeof(*s));
    if (!s)
        return NULL;
    int ret = open_movie(s, path);
    if (ret < 0)
        goto failed;
    ret = avformat_find_stream_info(s->demux, NULL);
    if (ret < 0)
        goto failed;
    ret = av_find_best_stream(s->demux, AVMEDIA_TYPE_VIDEO, -1, -1, NULL, 0);
    if (ret < 0)
        goto failed;
    s->video = ret;
    const AVStream *v = s->demux->streams[s->video];
    const AVCodecParameters *p = v->codecpar;
    ret = AVERROR_INVALIDDATA;
    if (p->codec_id != AV_CODEC_ID_H264 || p->width != WIDTH || p->height != HEIGHT ||
        v->time_base.num <= 0 || v->time_base.den <= 0)
        goto failed;
    s->rate = v->avg_frame_rate;
    if (s->rate.num < 1 || s->rate.den < 1 || av_q2d(s->rate) < 1 || av_q2d(s->rate) > 60)
        goto failed;
    s->start = v->start_time == AV_NOPTS_VALUE ? 0 : v->start_time;
    s->period = v->duration > 0 ? v->duration :
                av_rescale_q(v->nb_frames, av_inv_q(s->rate), v->time_base);
    const AVCodec *codec = avcodec_find_decoder_by_name("h264_rkmpp");
    ret = AVERROR_DECODER_NOT_FOUND;
    if (!codec)
        goto failed;
    ret = AVERROR(ENOMEM);
    s->decoder = avcodec_alloc_context3(codec);
    s->packet = av_packet_alloc();
    if (!s->decoder || !s->packet)
        goto failed;
    for (int i = 0; i < KEEP; ++i) {
        s->frames[i] = av_frame_alloc();
        if (!s->frames[i])
            goto failed;
    }
    ret = avcodec_parameters_to_context(s->decoder, p);
    if (ret < 0)
        goto failed;
    s->decoder->pkt_timebase = v->time_base;
    s->decoder->get_format = prime_only;
    s->decoder->extra_hw_frames = KEEP;
    /* Both the native and patched RKMPP decoders create their own hwdevice.
     * Only the latter has a configurable compressed output mode. */
    AVDictionary *options = NULL;
    av_dict_set(&options, "afbc", "0", 0);
    ret = avcodec_open2(s->decoder, codec, &options);
    av_dict_free(&options);
    if (ret < 0)
        goto failed;
    return s;

failed:
    fail("open built-in H.264 stream", ret);
    rk_close(s);
    return NULL;
}

static int next_packet(RkStream *s)
{
    AVPacket *pkt = s->packet;
    for (;;) {
        int ret = av_read_frame(s->demux, pkt);
        if (ret == AVERROR_EOF) {
            if (!s->packets_in_pass)
                return AVERROR_INVALIDDATA;
            /* The next pass starts with an IDR. Seek only the demuxer so the
             * decoder can finish the previous pass without EOS or a reset.
             * Timestamps remain monotonic across the join. */
            ret = av_seek_frame(s->demux, s->video, s->start, AVSEEK_FLAG_BACKWARD);
            if (ret < 0)
                return ret;
            s->packets_in_pass = 0;
            s->shift += s->period;
            continue;
        }
        if (ret < 0)
            return ret;
        if (pkt->stream_index != s->video || !pkt->size) {
            av_packet_unref(pkt);
            continue;
        }
        if (!s->packets_in_pass && !(pkt->flags & AV_PKT_FLAG_KEY)) {
            av_packet_unref(pkt);
            return AVERROR_INVALIDDATA;
        }
        if (pkt->pts != AV_NOPTS_VALUE)
            pkt->pts += s->shift;
        if (pkt->dts != AV_NOPTS_VALUE)
            pkt->dts += s->shift;
        ++s->packets_in_pass;
        s->pending = 1;
        return 0;
    }
}

static int export_frame(const AVFrame *f, struct RkFrame *out)
{
    if (f->format != AV_PIX_FMT_DRM_PRIME || !f->data[0] ||
        f->width != WIDTH || f->height != HEIGHT)
        return AVERROR_INVALIDDATA;
    const AVDRMFrameDescriptor *d = (const AVDRMFrameDescriptor *)f->data[0];
    const AVDRMObjectDescriptor *obj = &d->objects[0];
    const AVDRMLayerDescriptor *layer = &d->layers[0];
    if (d->nb_objects != 1 || d->nb_layers != 1 || obj->fd < 0 ||
        obj->format_modifier != 0 || layer->format != MKTAG('N','V','1','2') ||
        layer->nb_planes != 2)
        return AVERROR_INVALIDDATA;
    struct RkFrame frame = { .fd = obj->fd, .width = f->width, .height = f->height };
    for (int i = 0; i < 2; ++i) {
        const AVDRMPlaneDescriptor *plane = &layer->planes[i];
        if (plane->object_index || plane->pitch < WIDTH || plane->pitch > UINT32_MAX ||
            plane->offset < 0 || plane->offset > UINT32_MAX)
            return AVERROR_INVALIDDATA;
        uint64_t rows = i ? HEIGHT / 2 : HEIGHT;
        if (plane->offset + (rows - 1) * plane->pitch + WIDTH > obj->size)
            return AVERROR_INVALIDDATA;
        frame.pitches[i] = (uint32_t)plane->pitch;
        frame.offsets[i] = (uint32_t)plane->offset;
    }
    *out = frame;
    return 0;
}

int rk_next(RkStream *s, struct RkFrame *out)
{
    if (!s || !out)
        return -1;
    AVFrame *f = s->frames[s->slot];
    int64_t deadline = av_gettime_relative() + 3000000;
    for (;;) {
        /* Only the oldest slot is released by receive_frame. All newer
         * borrowed dma-bufs remain referenced even across a demuxer seek. */
        int ret = avcodec_receive_frame(s->decoder, f);
        if (ret == 0) {
            ret = export_frame(f, out);
            if (ret < 0)
                return fail("expected single-object linear NV12", ret);
            s->slot = (s->slot + 1) % KEEP;
            return 0;
        }
        if (ret != AVERROR(EAGAIN))
            return fail("receive", ret);
        if (av_gettime_relative() >= deadline)
            return fail("decoder stalled", AVERROR(ETIMEDOUT));
        if (!s->pending && (ret = next_packet(s)) < 0)
            return fail("read or rewind", ret);
        ret = avcodec_send_packet(s->decoder, s->packet);
        if (ret == AVERROR(EAGAIN)) {
            av_usleep(500);
            continue;  /* Retry the very same packet after collecting output. */
        }
        av_packet_unref(s->packet);
        s->pending = 0;
        if (ret < 0)
            return fail("submit", ret);
    }
}

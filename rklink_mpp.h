/* One complete Annex B access unit per call. MPP consumes compressed bytes on
 * its input thread. Its independent output thread can present the last update
 * even when Windows stops encoding a motionless desktop. */
#pragma once
#include <drm_fourcc.h>
#include <libavutil/hwcontext_drm.h>
#include <libavutil/frame.h>
#include <libavutil/mem.h>
#include <rk_mpi.h>
#include <mpp_packet.h>
#include <mpp_frame.h>
#include <mpp_buffer.h>

typedef struct {
    MppCtx ctx;
    MppApi *api;
    MppBufferGroup pool;
} Decoder;

static int decoder_init(Decoder *d)
{
    RK_S64 timeout=60;
    RK_U32 yes=1;
    if(mpp_create(&d->ctx,&d->api)!=MPP_OK) return -1;
    if(d->api->control(d->ctx,MPP_SET_OUTPUT_TIMEOUT,&timeout)!=MPP_OK ||
       mpp_init(d->ctx,MPP_CTX_DEC,MPP_VIDEO_CodingAVC)!=MPP_OK) return -1;
    /* WebRTC H.264 has no display reordering. Don't wait for the next picture. */
    d->api->control(d->ctx,MPP_DEC_SET_IMMEDIATE_OUT,&yes);
    return 0;
}

static void decoder_destroy(Decoder *d)
{
    if(d->ctx) mpp_destroy(d->ctx);
    if(d->pool) mpp_buffer_group_put(d->pool);
}

static int valid_size(int width,int height)
{
    return width>=32 && height>=32 && width<=1920 && height<=1920 &&
           !((width|height)&1) && width*height<=1920*1088;
}

static int decoder_submit(Decoder *d,void *bytes,size_t size)
{
    MppPacket packet=NULL;
    if(!size || size>4*1024*1024 || mpp_packet_init(&packet,bytes,size)!=MPP_OK)
        return -1;
    gint64 now=g_get_monotonic_time();
    mpp_packet_set_pts(packet,now);
    int rc=-1;
    do {
        if(d->api->decode_put_packet(d->ctx,packet)==MPP_OK){ rc=0; break; }
        g_usleep(1000);
    } while(g_get_monotonic_time()-now<120000);
    mpp_packet_deinit(&packet);
    return rc;
}

/* Reusing the MPP pool leaves any current/pending scanout references alive
 * when congestion control changes resolution. */
static int decoder_resize(Decoder *d,MppFrame m)
{
    size_t size=mpp_frame_get_buf_size(m);
    if(!size || size>8*1024*1024) return -1;
    if(!d->pool) {
        if(mpp_buffer_group_get_internal(&d->pool,MPP_BUFFER_TYPE_DRM)!=MPP_OK ||
           d->api->control(d->ctx,MPP_DEC_SET_EXT_BUF_GROUP,d->pool)!=MPP_OK) return -1;
    } else if(mpp_buffer_group_clear(d->pool)!=MPP_OK) return -1;
    if(mpp_buffer_group_limit_config(d->pool,size,20)!=MPP_OK) return -1;
    return d->api->control(d->ctx,MPP_DEC_SET_INFO_CHANGE_READY,NULL)==MPP_OK ? 0:-1;
}

static void release_mpp(void *opaque,uint8_t *desc)
{
    MppFrame frame=opaque;
    mpp_frame_deinit(&frame);
    av_free(desc);
}

/* Only the small plane descriptor is allocated. The frame's AVBuffer holds
 * MPP's reference until the following blocking atomic commit has finished. */
static int wrap_mpp(MppFrame m,AVFrame *out)
{
    MppBuffer buffer=mpp_frame_get_buffer(m);
    unsigned pitch=mpp_frame_get_hor_stride(m), rows=mpp_frame_get_ver_stride(m);
    int w=mpp_frame_get_width(m),h=mpp_frame_get_height(m);
    if(!buffer || pitch<(unsigned)w || pitch>16384 || rows<(unsigned)h || rows>4096 ||
       mpp_frame_get_fmt(m)!=MPP_FMT_YUV420SP || mpp_buffer_get_fd(buffer)<0 ||
       ((uint64_t)rows+h/2)*pitch>mpp_buffer_get_size(buffer)) return -1;
    AVDRMFrameDescriptor *desc=av_mallocz(sizeof(*desc));
    if(!desc) return -1;
    desc->nb_objects=1;
    desc->objects[0].fd=mpp_buffer_get_fd(buffer);
    desc->objects[0].size=mpp_buffer_get_size(buffer);
    desc->nb_layers=1;
    desc->layers[0].format=DRM_FORMAT_NV12;
    desc->layers[0].nb_planes=2;
    desc->layers[0].planes[0].pitch=pitch;
    desc->layers[0].planes[1].pitch=pitch;
    desc->layers[0].planes[1].offset=pitch*rows;
    out->buf[0]=av_buffer_create((uint8_t *)desc,sizeof(*desc),release_mpp,m,0);
    if(!out->buf[0]){ av_free(desc); return -1; }
    out->format=AV_PIX_FMT_DRM_PRIME;
    out->width=w;
    out->height=h;
    out->colorspace=mpp_frame_get_colorspace(m)==1 ? AVCOL_SPC_BT709 : AVCOL_SPC_UNSPECIFIED;
    out->pts=mpp_frame_get_pts(m);
    out->data[0]=(uint8_t *)desc;
    return 1;
}

/* 1 = picture, 0 = timeout / information change / damaged picture, -1 = fault */
static int decoder_read(Decoder *d,AVFrame *out)
{
    MppFrame m=NULL;
    MPP_RET ret=d->api->decode_get_frame(d->ctx,&m);
    /* Some board MPP builds return NOK instead of ERR_TIMEOUT on an empty
     * poll. Never busy-spin, and let the input/output watchdog detect stalls. */
    if(ret==MPP_NOK && !m){ g_usleep(1000); return 0; }
    if(ret==MPP_ERR_TIMEOUT || (ret==MPP_OK && !m)) return 0;
    if(ret!=MPP_OK || !m) return -1;
    int result=0;
    if(mpp_frame_get_discard(m) || mpp_frame_get_errinfo(m)) result=0;
    else if(!valid_size(mpp_frame_get_width(m),mpp_frame_get_height(m))) result=-1;
    else if(mpp_frame_get_info_change(m)) result=decoder_resize(d,m);
    else result=wrap_mpp(m,out);
    if(result!=1) mpp_frame_deinit(&m);
    return result;
}

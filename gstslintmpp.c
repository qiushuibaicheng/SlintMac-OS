/* Browser-only GstVideoDecoder. GStreamer owns demux, timestamps and output.
 * The decoder sees parsed access units, never a URL, cookies or a DRM master.
 * The WebProcess uses a private socket, never the device. Its only local
 * decoders are the software H.264/HEVC fallbacks. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>
#include <gst/allocators/gstdmabuf.h>
#include <gst/video/gstvideodecoder.h>
#include <gst/video/video.h>
#include <libavcodec/avcodec.h>
#include <libavutil/mem.h>
#include "rkdisplay.h"
#include "slint_codec_ipc.h"

#define PACKAGE "slintmpp"
#define DEC(s) GST_VIDEO_DECODER(s)
#define MPP(d) ((SlintMpp *)(d))
#define DECODE_FAILED GST_FLOW_CUSTOM_ERROR_1
#define CONVERT_FAILED GST_FLOW_CUSTOM_ERROR_2
GST_DEBUG_CATEGORY_STATIC(slint_mpp_debug);
#define GST_CAT_DEFAULT slint_mpp_debug

enum { MAX_DIRECT=5, MAX_PENDING_BYTES=32*1024*1024 };
typedef struct {int fd;gint outstanding,failed;} Peer;
/* Optional libyuv ABI. The normal NV12 path loads no additional library. */
typedef struct {
    void *lib;
    int (*rgb)(const guint8 *,int,const guint8 *,int,guint8 *,int,const void *,int,int);
    int (*scale)(const guint8 *,int,const guint8 *,int,int,int,guint8 *,int,guint8 *,int,int,int,int);
    const void *matrix;
    guint8 *scratch;
    gboolean disabled,remote;
    int width,height; /* visible source size before any optional reduction */
} Conversion;
typedef struct {
    GstVideoDecoder parent;
    GstVideoCodecState *input;
    GstVideoInfo output;
    Conversion conversion;
    GstAllocator *allocator;
    AVCodecContext *codec;
    AVFrame *picture;
    Peer *peer;
    gboolean hevc,allow_meta,copy_only,waiting_sync;
    guint pending;
    gsize pending_bytes;
    int stats;
    gint64 reported;
    guint64 hardware,software,direct;
    gint64 last_web_frame;
    guint catchup;
} SlintMpp;
typedef struct { GstVideoDecoderClass parent; } SlintMppClass;
G_DEFINE_ABSTRACT_TYPE(SlintMpp,slint_mpp,GST_TYPE_VIDEO_DECODER)

/* One append per second to a private session file. No media identifiers.
 * monotonic_us pid codec width height hardware_frames software_frames direct_frames */
static int open_stats(void)
{
    const char *name=g_getenv("SLINT_BROWSER_STATS");
    if(!name || !g_str_has_prefix(name,"/run/") || !g_str_has_suffix(name,"/stats") ||
       strstr(name,"/../"))return -1;
    int fd=open(name,O_WRONLY|O_APPEND|O_CREAT|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK,0600);
    struct stat st;
    if(fd>=0 && (fstat(fd,&st)||!S_ISREG(st.st_mode)||st.st_uid!=geteuid()||st.st_nlink!=1)){
        close(fd);
        return -1;
    }
    return fd;
}

static void report(SlintMpp *s,gboolean final)
{
    gint64 t=g_get_monotonic_time();
    if(!s->hardware&&!s->software)return;
    if(!final && s->reported && t-s->reported<G_USEC_PER_SEC)return;
    s->reported=t;
    GST_INFO_OBJECT(s,"%dx%d hw=%"G_GUINT64_FORMAT" sw=%"G_GUINT64_FORMAT
        " direct=%"G_GUINT64_FORMAT,s->output.width,s->output.height,
        s->hardware,s->software,s->direct);
    if(s->stats<0)return;
    struct stat st;
    if(!fstat(s->stats,&st) && st.st_size>256*1024 && ftruncate(s->stats,0)){
        close(s->stats);s->stats=-1;return;
    }
    char line[180];
    int n=g_snprintf(line,sizeof line,"%"G_GINT64_FORMAT" %d %d %d %d %"
        G_GUINT64_FORMAT" %"G_GUINT64_FORMAT" %"G_GUINT64_FORMAT"\n",
        t,(int)getpid(),s->hevc?265:264,s->conversion.width,s->conversion.height,
        s->hardware,s->software,s->direct);
    if(n<=0 || n>=(int)sizeof line || write(s->stats,line,n)!=n){
        close(s->stats);s->stats=-1;
    }
}

static enum AVPixelFormat software_format(AVCodecContext *ctx,const enum AVPixelFormat *formats)
{
    (void)ctx;
    for(;*formats!=AV_PIX_FMT_NONE;formats++)
        if(*formats==AV_PIX_FMT_YUV420P||*formats==AV_PIX_FMT_YUVJ420P||
           *formats==AV_PIX_FMT_NV12)return *formats;
    return AV_PIX_FMT_NONE;
}

static gboolean open_software(SlintMpp *s)
{
    const char *name=s->hevc?"hevc":"h264";
    const AVCodec *codec=avcodec_find_decoder_by_name(name);
    if(!codec)return FALSE;
    AVCodecContext *ctx=avcodec_alloc_context3(codec);
    if(!ctx)return FALSE;
    ctx->width=s->input->info.width;
    ctx->height=s->input->info.height;
    ctx->max_pixels=VIDEO_PIXELS;
    ctx->pkt_timebase=(AVRational){1,1000000};
    GstBuffer *extra=s->input->codec_data;
    if(extra){
        gsize n=gst_buffer_get_size(extra);
        if(n>SC_MAX_EXTRA)goto fail;
        ctx->extradata=av_mallocz(n+AV_INPUT_BUFFER_PADDING_SIZE);
        if(!ctx->extradata || gst_buffer_extract(extra,0,ctx->extradata,n)!=n)goto fail;
        ctx->extradata_size=(int)n;
    }
    ctx->get_format=software_format;
    ctx->thread_count=2;
    ctx->thread_type=FF_THREAD_SLICE;
    if(avcodec_open2(ctx,codec,NULL)<0)goto fail;
    s->codec=ctx;
    GST_INFO_OBJECT(s,"opened %s",name);
    return TRUE;
fail:
    avcodec_free_context(&ctx);
    return FALSE;
}

/* Bound both cuts of IPC. The WebProcess cannot request files or any
 * backend operations besides decoding this connection's one video stream. */
static int sealed_copy(const guint8 *data,gsize n)
{
    int fd=memfd_create("slint-au",MFD_CLOEXEC|MFD_ALLOW_SEALING);
    if(fd<0)return -1;
    const int seals=F_SEAL_WRITE|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_SEAL;
    struct stat st;
    if(write(fd,data,n)!=(ssize_t)n || lseek(fd,0,SEEK_SET)!=0 ||
       fcntl(fd,F_ADD_SEALS,seals)<0 || fstat(fd,&st) || st.st_size!=(off_t)n){
        close(fd);
        return -1;
    }
    return fd;
}

static gboolean request(Peer *peer,SlintCodecMsg *message,GstBuffer *payload)
{
    if(g_atomic_int_get(&peer->failed))return FALSE;
    gsize n=payload?gst_buffer_get_size(payload):0;
    if(n>(message->op==SC_OPEN?SC_MAX_EXTRA:SC_MAX_AU))return FALSE;
    GstMapInfo map=GST_MAP_INFO_INIT;
    if(n && !gst_buffer_map(payload,&map,GST_MAP_READ))return FALSE;
    message->magic=SLINT_CODEC_MAGIC;
    message->size=n;
    struct iovec io[]={{message,sizeof *message},{map.data,n}};
    struct msghdr msg={.msg_iov=io,.msg_iovlen=1};
    union {struct cmsghdr align;unsigned char bytes[CMSG_SPACE(sizeof(int))];} ctrl={0};
    int fd=-1;
    ssize_t expected=sizeof *message;
    if(n>SC_INLINE){
        fd=sealed_copy(map.data,n);
        if(fd<0){gst_buffer_unmap(payload,&map);return FALSE;}
        msg.msg_control=ctrl.bytes;msg.msg_controllen=sizeof ctrl.bytes;
        struct cmsghdr *h=CMSG_FIRSTHDR(&msg);
        h->cmsg_level=SOL_SOCKET;h->cmsg_type=SCM_RIGHTS;
        h->cmsg_len=CMSG_LEN(sizeof fd);
        memcpy(CMSG_DATA(h),&fd,sizeof fd);
    }else if(n){
        msg.msg_iovlen=2;
        expected+=n;
    }
    ssize_t sent=sendmsg(peer->fd,&msg,MSG_NOSIGNAL);
    if(fd>=0)close(fd);
    if(n)gst_buffer_unmap(payload,&map);
    return sent==expected;
}

static gboolean receive_reply(Peer *peer,SlintCodecMsg *reply,int *frame_fd)
{
    union {struct cmsghdr align;unsigned char bytes[CMSG_SPACE(2*sizeof(int))];} ctrl;
    struct iovec io={reply,sizeof *reply};
    struct msghdr msg={.msg_iov=&io,.msg_iovlen=1,.msg_control=ctrl.bytes,
                       .msg_controllen=sizeof ctrl.bytes};
    ssize_t n=recvmsg(peer->fd,&msg,MSG_CMSG_CLOEXEC);
    if(n<0)return FALSE;
    int fd=-1;
    gboolean valid=n==sizeof *reply && !(msg.msg_flags&(MSG_TRUNC|MSG_CTRUNC)) &&
                   reply->magic==SLINT_CODEC_MAGIC;
    for(struct cmsghdr *h=CMSG_FIRSTHDR(&msg);h;h=CMSG_NXTHDR(&msg,h)){
        if(h->cmsg_level!=SOL_SOCKET||h->cmsg_type!=SCM_RIGHTS){valid=FALSE;continue;}
        int *files=(int *)CMSG_DATA(h);
        for(size_t j=0;j<(h->cmsg_len-CMSG_LEN(0))/sizeof(int);j++){
            if(fd<0)fd=files[j];else{valid=FALSE;close(files[j]);}
        }
    }
    if(valid && reply->op==SC_OK && fd<0)return TRUE;
    if(valid && frame_fd && reply->op==SC_FRAME && fd>=0 && reply->lease){
        *frame_fd=fd;
        return TRUE;
    }
    if(fd>=0)close(fd);
    return FALSE;
}

static void close_peer(gpointer data){close(((Peer *)data)->fd);}

static void detach(SlintMpp *s)
{
    if(s->peer)g_atomic_rc_box_release_full(s->peer,close_peer);
    s->peer=NULL;
}

static gboolean connect_worker(SlintMpp *s)
{
    const char *path=g_getenv(SLINT_CODEC_SOCKET_ENV);
    struct sockaddr_un addr={.sun_family=AF_UNIX};
    if(!path||path[0]!='/'||strlen(path)>=sizeof addr.sun_path)return FALSE;
    g_strlcpy(addr.sun_path,path,sizeof addr.sun_path);
    int fd=socket(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC,0);
    if(fd<0)return FALSE;
    struct timeval timeout={.tv_sec=1,.tv_usec=500000};
    struct ucred cred;
    socklen_t len=sizeof cred;
    if(setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&timeout,sizeof timeout)||
       setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof timeout)||
       connect(fd,(struct sockaddr *)&addr,sizeof addr)||
       getsockopt(fd,SOL_SOCKET,SO_PEERCRED,&cred,&len)||cred.uid!=geteuid()){
        close(fd);
        return FALSE;
    }
    s->peer=g_atomic_rc_box_new0(Peer);
    s->peer->fd=fd;
    SlintCodecMsg msg={.op=SC_OPEN,.codec=s->hevc?SC_H265:SC_H264,
        .width=s->input->info.width,.height=s->input->info.height};
    if(!request(s->peer,&msg,s->input->codec_data)||!receive_reply(s->peer,&msg,NULL)){
        detach(s);
        return FALSE;
    }
    GST_INFO_OBJECT(s,"connected to RKMPP decoder");
    return TRUE;
}

/* A GstBuffer can be split, shallow copied or held after a seek or teardown.
 * Attach the decoder's lease to the root memory. The release callback may run
 * on any thread, so it sends a single nonblocking datagram and reads no reply. */
static void release_slot(Peer *peer,guint32 id)
{
    SlintCodecMsg msg={.magic=SLINT_CODEC_MAGIC,.op=SC_RELEASE,.lease=id};
    if(send(peer->fd,&msg,sizeof msg,MSG_NOSIGNAL|MSG_DONTWAIT)!=sizeof msg)
        g_atomic_int_set(&peer->failed,1);
}
typedef struct {Peer *peer;guint32 id;} Lease;
static void release_picture(gpointer data)
{
    Lease *lease=data;
    release_slot(lease->peer,lease->id);
    g_atomic_int_add(&lease->peer->outstanding,-1);
    g_atomic_rc_box_release_full(lease->peer,close_peer);
    g_free(lease);
}

typedef struct {
    gsize offset[GST_VIDEO_MAX_PLANES],size;
    gint stride[GST_VIDEO_MAX_PLANES],fd;
} Layout;

static gboolean describe(const SlintCodecMsg *f,int fd,Layout *layout)
{
    struct stat st;
    if(!video_size_ok(f->width,f->height)||f->size>SC_MAX_FRAME||
       fstat(fd,&st)||(st.st_size>0 && st.st_size<f->size))return FALSE;
    layout->fd=fd;
    layout->size=f->size;
    for(int i=0;i<2;i++){
        guint pitch=f->stride[i];
        if(pitch<f->width || pitch>16384 || f->offset[i]>f->size ||
           (guint64)f->offset[i]+((f->height>>i)-1)*pitch+f->width>f->size)return FALSE;
        layout->stride[i]=pitch;
        layout->offset[i]=f->offset[i];
    }
    return TRUE;
}

/* A linear CPU-mappable DMA-BUF can carry ordinary video/x-raw NV12 caps.
 * Do not advertise a DMA_DRM-only pad to WebKit's software video sink. */
static GstBuffer *dma_buffer(SlintMpp *s,const Layout *layout)
{
    int fd=fcntl(layout->fd,F_DUPFD_CLOEXEC,3);
    if(fd<0)return NULL;
    GstMemory *mem=gst_dmabuf_allocator_alloc(s->allocator,fd,layout->size);
    if(!mem){close(fd);return NULL;}
    GST_MINI_OBJECT_FLAG_SET(mem,GST_MEMORY_FLAG_READONLY);
    GstBuffer *buf=gst_buffer_new();
    gst_buffer_append_memory(buf,mem);
    return buf;
}

static gboolean export_direct(SlintMpp *s,GstBuffer *buf,Layout *layout,guint32 id)
{
    GstVideoInfo *info=&s->output;
    if(s->copy_only || g_atomic_int_get(&s->peer->outstanding)>=MAX_DIRECT)return FALSE;
    if(!s->allow_meta){
        for(int i=0;i<2;i++)
            if(layout->offset[i]!=info->offset[i] || layout->stride[i]!=info->stride[i])return FALSE;
        if(layout->size<info->size)return FALSE;
        gst_buffer_resize(buf,0,info->size);
    }else if(!gst_buffer_add_video_meta_full(buf,GST_VIDEO_FRAME_FLAG_NONE,
             GST_VIDEO_FORMAT_NV12,info->width,info->height,2,layout->offset,layout->stride))
        return FALSE;
    Lease *lease=g_new(Lease,1);
    lease->id=id;
    lease->peer=g_atomic_rc_box_acquire(s->peer);
    g_atomic_int_inc(&lease->peer->outstanding);
    GstMemory *mem=gst_buffer_peek_memory(buf,0);
    /* Resizing read-only memory may create a submemory. A later shallow
     * slice can keep just the root allocation, without the intermediate. */
    while(mem->parent)mem=mem->parent;
    gst_mini_object_set_qdata(GST_MINI_OBJECT(mem),
        g_quark_from_static_string("slint-rkmpp-reference"),lease,release_picture);
    return TRUE;
}

/* Copy only visible rows when the consumer cannot interpret padding.
 * A software fallback may also need planar 4:2:0 interleaved into NV12. */
static GstFlowReturn copy_nv12(SlintMpp *s,GstVideoCodecFrame *frame,
                              GstBuffer *dma,const Layout *layout)
{
    const AVFrame *pic=s->picture;
    const int w=s->output.width,h=s->output.height;
    const guint8 *src[3]={0};
    int stride[3]={0};
    GstMapInfo map=GST_MAP_INFO_INIT;
    gboolean planar=FALSE;
    if(dma){
        if(!gst_buffer_map(dma,&map,GST_MAP_READ))return DECODE_FAILED;
        for(int i=0;i<2;i++){
            src[i]=map.data+layout->offset[i];
            stride[i]=layout->stride[i];
        }
    }else{
        planar=pic->format==AV_PIX_FMT_YUV420P || pic->format==AV_PIX_FMT_YUVJ420P;
        if(!planar && pic->format!=AV_PIX_FMT_NV12)return DECODE_FAILED;
        for(int i=0;i<(planar?3:2);i++){
            stride[i]=pic->linesize[i];
            if(!pic->data[i] || stride[i]<(i&&planar?w/2:w))return DECODE_FAILED;
            src[i]=pic->data[i]+(pic->crop_top>>(i!=0))*stride[i]+(pic->crop_left>>(i&&planar));
        }
    }
    GstFlowReturn rc=gst_video_decoder_allocate_output_frame(DEC(s),frame);
    if(rc==GST_FLOW_OK){
        GstVideoFrame out;
        if(!gst_video_frame_map(&out,&s->output,frame->output_buffer,GST_MAP_WRITE))rc=GST_FLOW_ERROR;
        else{
            for(int i=0;i<2;i++){
                guint8 *dst=GST_VIDEO_FRAME_PLANE_DATA(&out,i);
                int pitch=GST_VIDEO_FRAME_PLANE_STRIDE(&out,i);
                for(int y=0;y<(h>>i);y++,dst+=pitch){
                    const guint8 *row=src[i]+y*stride[i];
                    if(!i || !planar)memcpy(dst,row,w);
                    else{
                        const guint8 *v=src[2]+y*stride[2];
                        for(int x=0;x<w/2;x++){dst[2*x]=row[x];dst[2*x+1]=v[x];}
                    }
                }
            }
            gst_video_frame_unmap(&out);
        }
    }
    if(dma)gst_buffer_unmap(dma,&map);
    return rc;
}

static gboolean allocation(GstVideoDecoder *dec,GstQuery *query)
{
    MPP(dec)->allow_meta=gst_query_find_allocation_meta(query,GST_VIDEO_META_API_TYPE,NULL);
    return GST_VIDEO_DECODER_CLASS(slint_mpp_parent_class)->decide_allocation(dec,query);
}

static void conversion_init(Conversion *c)
{
    gboolean rgb=!g_strcmp0(g_getenv("SLINT_MPP_RGB"),"1");
    gboolean scale=!g_strcmp0(g_getenv("SLINT_MPP_720"),"1");
    if(!rgb && !scale)return;
    c->lib=dlopen("libyuv.so.0",RTLD_NOW|RTLD_LOCAL);
    if(!c->lib)return;
    if(rgb)c->rgb=dlsym(c->lib,"NV12ToARGBMatrix");
    if(scale)c->scale=dlsym(c->lib,"NV12Scale");
}

/* Respect the input matrix and quantization range. Leave unsupported
 * colorimetry to the standard downstream converter. */
static const void *rgb_matrix(SlintMpp *s,int w,int h)
{
    GstStructure *caps=gst_caps_get_structure(s->input->caps,0);
    const char *tag=gst_structure_get_string(caps,"colorimetry");
    GstVideoColorimetry color={0};
    if(tag && !gst_video_colorimetry_from_string(&color,tag))return NULL;
    gboolean hd=w>=1280||h>576;
    if(color.matrix==GST_VIDEO_COLOR_MATRIX_BT709)hd=TRUE;
    else if(color.matrix==GST_VIDEO_COLOR_MATRIX_BT601)hd=FALSE;
    else if(color.matrix!=GST_VIDEO_COLOR_MATRIX_UNKNOWN)return NULL;
    gboolean full=color.range==GST_VIDEO_COLOR_RANGE_0_255;
    return dlsym(s->conversion.lib,hd?(full?"kYuvF709Constants":"kYuvH709Constants"):
                                      (full?"kYuvJPEGConstants":"kYuvI601Constants"));
}

static gboolean configure_output(SlintMpp *s,GstVideoFormat format,int w,int h)
{
    GstVideoCodecState *out=gst_video_decoder_set_output_state(DEC(s),format,w,h,s->input);
    if(!out)return FALSE;
    if(format!=GST_VIDEO_FORMAT_NV12){
        out->info.colorimetry.range=GST_VIDEO_COLOR_RANGE_0_255;
        out->info.colorimetry.matrix=GST_VIDEO_COLOR_MATRIX_RGB;
        out->info.chroma_site=GST_VIDEO_CHROMA_SITE_UNKNOWN;
    }
    s->output=out->info;
    gst_video_codec_state_unref(out);
    if(!gst_video_decoder_negotiate(DEC(s)))return FALSE;
    GST_INFO_OBJECT(s,"source=%dx%d output=%dx%d %s",s->conversion.width,s->conversion.height,
                    w,h,gst_video_format_to_string(format));
    return TRUE;
}

static gboolean peer_accepts(SlintMpp *s,GstVideoFormat format,int w,int h)
{
    GstCaps *filter=gst_caps_new_simple("video/x-raw","format",G_TYPE_STRING,
        gst_video_format_to_string(format),"width",G_TYPE_INT,w,"height",G_TYPE_INT,h,NULL);
    GstCaps *allowed=gst_pad_peer_query_caps(GST_VIDEO_DECODER_SRC_PAD(s),filter);
    gboolean ok=allowed&&!gst_caps_is_empty(allowed);
    if(allowed)gst_caps_unref(allowed);
    gst_caps_unref(filter);
    return ok;
}

static gboolean select_output(SlintMpp *s,int w,int h,gboolean remote)
{
    Conversion *c=&s->conversion;
    c->width=w;c->height=h;c->remote=remote;
    /* Downscale only on explicit request. The visible aspect and pixel
     * aspect stay unchanged. WebKit can report the smaller intrinsic size. */
    if(remote && !c->disabled && c->lib){
        gboolean wide=c->scale && w>=1920 && h>=1080 && w*9==h*16;
        gboolean tall=c->scale && w>=720 && h>=1280 && w*16==h*9;
        gboolean reduce=wide || tall;
        int dw=tall?432:wide?1280:w,dh=tall?768:wide?720:h;
        c->matrix=c->rgb?rgb_matrix(s,w,h):NULL;
        if(c->matrix){
            GstVideoFormat fmt=GST_VIDEO_FORMAT_BGRx;
            if(!peer_accepts(s,fmt,dw,dh))fmt=GST_VIDEO_FORMAT_BGRA;
            if((fmt==GST_VIDEO_FORMAT_BGRx || peer_accepts(s,fmt,dw,dh)) &&
               configure_output(s,fmt,dw,dh))return TRUE;
        }
        if(reduce && peer_accepts(s,GST_VIDEO_FORMAT_NV12,dw,dh) &&
           configure_output(s,GST_VIDEO_FORMAT_NV12,dw,dh))return TRUE;
    }
    return configure_output(s,GST_VIDEO_FORMAT_NV12,w,h);
}

/* Map the incoming DMA-BUF once. A standalone scale or RGB conversion
 * writes directly into the final negotiated pool buffer. Only the combined
 * case needs a reusable NV12 scratch image, at most 1280x720. */
static GstFlowReturn convert_dma(SlintMpp *s,GstVideoCodecFrame *frame,
                                 GstBuffer *dma,const Layout *layout)
{
    Conversion *c=&s->conversion;
    const int w=s->output.width,h=s->output.height;
    gboolean rgb=GST_VIDEO_INFO_FORMAT(&s->output)!=GST_VIDEO_FORMAT_NV12;
    gboolean reduce=w!=c->width;
    if(rgb && reduce && !c->scratch){
        c->scratch=g_try_malloc(1280*720*3/2);
        if(!c->scratch)return CONVERT_FAILED;
    }
    GstMapInfo input=GST_MAP_INFO_INIT;
    if(!gst_buffer_map(dma,&input,GST_MAP_READ))return CONVERT_FAILED;
    GstFlowReturn rc=gst_video_decoder_allocate_output_frame(DEC(s),frame);
    if(rc==GST_FLOW_OK){
        GstVideoFrame out;
        if(!gst_video_frame_map(&out,&s->output,frame->output_buffer,GST_MAP_WRITE))rc=CONVERT_FAILED;
        else{
            const guint8 *y=input.data+layout->offset[0],*uv=input.data+layout->offset[1];
            int ys=layout->stride[0],uvs=layout->stride[1];
            guint8 *dst=GST_VIDEO_FRAME_PLANE_DATA(&out,0);
            int stride=GST_VIDEO_FRAME_PLANE_STRIDE(&out,0);
            if(stride<(rgb?4*w:w))rc=CONVERT_FAILED;
            if(rc==GST_FLOW_OK && reduce){
                guint8 *sy=rgb?c->scratch:dst;
                guint8 *suv=rgb?c->scratch+w*h:GST_VIDEO_FRAME_PLANE_DATA(&out,1);
                int dy=rgb?w:stride,duv=rgb?w:GST_VIDEO_FRAME_PLANE_STRIDE(&out,1);
                /* libyuv kFilterBilinear=2, with both luma and chroma scaled. */
                if(duv<w || c->scale(y,ys,uv,uvs,c->width,c->height,sy,dy,suv,duv,w,h,2))
                    rc=CONVERT_FAILED;
                y=sy;uv=suv;ys=dy;uvs=duv;
            }
            /* ARM64 little-endian libyuv ARGB stores B,G,R,255 bytes. */
            if(rc==GST_FLOW_OK && rgb && c->rgb(y,ys,uv,uvs,dst,stride,c->matrix,w,h))
                rc=CONVERT_FAILED;
            gst_video_frame_unmap(&out);
        }
    }
    gst_buffer_unmap(dma,&input);
    return rc;
}

static void consumed(SlintMpp *s,GstVideoCodecFrame *frame)
{
    gsize size=gst_buffer_get_size(frame->input_buffer);
    s->pending_bytes-=MIN(s->pending_bytes,size);
    if(s->pending)s->pending--;
}

/* A parser may supply a header without a picture. Once output is making
 * progress, retire unmatched inputs well behind the reorder window. Never
 * use wall time or presentation timestamps here (pause, B-frames, seeks). */
static void retire_old_inputs(SlintMpp *s,guint32 matched)
{
    while(s->pending>1){
        GstVideoCodecFrame *old=gst_video_decoder_get_oldest_frame(DEC(s));
        if(!old)break;
        guint32 age=matched-old->system_frame_number;
        if(age<=32 || age>G_MAXINT32){
            gst_video_codec_frame_unref(old);
            break;
        }
        consumed(s,old);
        gst_video_decoder_release_frame(DEC(s),old);
    }
}

/* Follow the actual playback clock (including audio, MSE segments and seeks).
 * The presenter owns no media clock. Never let a detached or paused pipeline
 * run freely just because the video plane is hiding the browser. */
static gboolean present_tv(SlintMpp *s,GstVideoCodecFrame *frame,const SlintCodecMsg *msg)
{
    if(!(msg->flags&SC_REQUESTED))s->catchup=0;
    if(!(msg->flags&SC_REQUESTED) || !GST_CLOCK_TIME_IS_VALID(frame->pts) ||
       GST_STATE(DEC(s))!=GST_STATE_PLAYING || msg->width*9!=msg->height*16)return FALSE;
    GstSegment *seg=&DEC(s)->input_segment;
    if(seg->format!=GST_FORMAT_TIME || seg->rate!=1.0 || seg->applied_rate!=1.0)return FALSE;
    GstClockTime due=gst_segment_to_running_time(seg,GST_FORMAT_TIME,frame->pts);
    GstClockTime pos=gst_element_get_current_running_time(GST_ELEMENT(s));
    if(!GST_CLOCK_TIME_IS_VALID(due)||!GST_CLOCK_TIME_IS_VALID(pos))return FALSE;
    gint64 lead=GST_CLOCK_DIFF(pos,due)/1000;
    /* A slow software sink can have a backlog at the instant of handoff.
     * Do not spend a vblank or an RGB conversion on these stale frames.
     * Only skip a bounded burst before first scanout, preserving the page
     * underneath until a current frame is available. */
    if(!(msg->flags&SC_VISIBLE) && lead < -24000 && lead >= -250000 &&
       (!GST_CLOCK_TIME_IS_VALID(frame->duration) || frame->duration/1000 < (guint64)-lead) &&
       s->catchup<SC_MAX_CATCHUP){
        s->catchup++;
        goto consumed_direct;
    }
    if(lead < -120000 || lead > 250000)return FALSE;
    gint64 now=g_get_monotonic_time();
    SlintCodecMsg tick={.op=SC_PRESENT,.lease=msg->lease,.pts=now+lead,.flags=s->catchup};
    if(!request(s->peer,&tick,NULL))return FALSE;
    s->catchup=0;
    if(!(msg->flags&SC_VISIBLE)){
        s->last_web_frame=now;
        return FALSE;
    }
    /* Feed a real preview to the normal sink for pause, progress events
     * and immediate return to the page. No placeholder or black frames. */
    if(now-s->last_web_frame>=125000){
        s->last_web_frame=now;
        return FALSE;
    }
consumed_direct:
    s->hardware++;
    report(s,FALSE);
    consumed(s,frame);
    gst_video_decoder_release_frame(DEC(s),frame);
    return TRUE;
}

static GstFlowReturn output_picture(SlintMpp *s,const SlintCodecMsg *msg,int fd,gboolean *leased)
{
    AVFrame *pic=s->picture;
    GstVideoDecoder *dec=DEC(s);
    int w,h;
    gint64 pts;
    Layout layout={0};
    if(msg){
        if(!describe(msg,fd,&layout))return DECODE_FAILED;
        w=msg->width;h=msg->height;pts=msg->pts;
    }else{
        if(pic->width<=0 || pic->height<=0 || pic->width>VIDEO_SIDE || pic->height>VIDEO_SIDE ||
           pic->crop_left>=(gsize)pic->width || pic->crop_top>=(gsize)pic->height ||
           pic->crop_right>=(gsize)pic->width-pic->crop_left ||
           pic->crop_bottom>=(gsize)pic->height-pic->crop_top ||
           ((pic->crop_top|pic->crop_left)&1))return DECODE_FAILED;
        w=pic->width-pic->crop_left-pic->crop_right;
        h=pic->height-pic->crop_top-pic->crop_bottom;
        pts=pic->pts;
    }
    if(!video_size_ok(w,h))return DECODE_FAILED;
    Conversion *c=&s->conversion;
    if(!s->output.width || c->width!=w || c->height!=h || c->remote!=(msg!=NULL) ||
       gst_pad_check_reconfigure(GST_VIDEO_DECODER_SRC_PAD(dec))){
        if(!select_output(s,w,h,msg!=NULL))return GST_FLOW_NOT_NEGOTIATED;
    }
    /* Each AU's tag travels through reordering. Let the base class use
     * the matched frame's real timestamps, including after a segment seek. */
    GstVideoCodecFrame *frame=NULL;
    if(pts>0 && pts%1000==0)
        frame=gst_video_decoder_get_frame(dec,(gint)(pts/1000-1));
    if(frame)retire_old_inputs(s,frame->system_frame_number);
    if(!frame)frame=gst_video_decoder_get_oldest_frame(dec);
    if(!frame)return GST_FLOW_OK;
    if(msg && present_tv(s,frame,msg))return GST_FLOW_OK;
    GstBuffer *dma=NULL;
    GstFlowReturn rc=GST_FLOW_OK;
    if(msg && !(dma=dma_buffer(s,&layout)))rc=DECODE_FAILED;
    gboolean convert=dma && (GST_VIDEO_INFO_FORMAT(&s->output)!=GST_VIDEO_FORMAT_NV12 ||
                             s->output.width!=w);
    if(convert){
        rc=convert_dma(s,frame,dma,&layout);
        if(rc==CONVERT_FAILED){
            gst_clear_buffer(&frame->output_buffer);
            c->disabled=TRUE;
            GST_WARNING_OBJECT(s,"conversion unavailable, restoring native NV12");
            rc=select_output(s,w,h,TRUE)?GST_FLOW_OK:GST_FLOW_NOT_NEGOTIATED;
            convert=FALSE;
        }
    }
    if(rc==GST_FLOW_OK && !convert && dma && export_direct(s,dma,&layout,msg->lease)){
        frame->output_buffer=dma;
        *leased=TRUE;
        s->direct++;
    }else{
        if(rc==GST_FLOW_OK && !convert)rc=copy_nv12(s,frame,dma,&layout);
        if(dma)gst_buffer_unref(dma);
    }
    if(rc!=GST_FLOW_OK){
        gst_video_codec_frame_unref(frame);
        return rc;
    }
    if(msg)s->hardware++;else s->software++;
    report(s,FALSE);
    consumed(s,frame);
    return gst_video_decoder_finish_frame(dec,frame);
}

static GstFlowReturn pump_remote(SlintMpp *s,GstVideoCodecFrame *frame)
{
    SlintCodecMsg msg={.op=frame?SC_AU:SC_EOS};
    if(frame){
        msg.pts=((gint64)frame->system_frame_number+1)*1000;
        msg.flags=GST_VIDEO_CODEC_FRAME_IS_SYNC_POINT(frame)?SC_KEY:0;
    }
    if(!request(s->peer,&msg,frame?frame->input_buffer:NULL))return DECODE_FAILED;
    for(int i=0;i<=SC_MAX_PENDING;i++){
        int fd=-1;
        if(!receive_reply(s->peer,&msg,&fd))return DECODE_FAILED;
        if(msg.op==SC_OK)return GST_FLOW_OK;
        gboolean leased=FALSE;
        GstFlowReturn rc=output_picture(s,&msg,fd,&leased);
        close(fd);
        if(!leased)release_slot(s->peer,msg.lease);
        if(rc!=GST_FLOW_OK)return rc;
        if(GST_PAD_IS_FLUSHING(GST_VIDEO_DECODER_SINK_PAD(s)))return GST_FLOW_FLUSHING;
        msg=(SlintCodecMsg){.op=SC_PULL};
        if(!request(s->peer,&msg,NULL))return DECODE_FAILED;
    }
    return DECODE_FAILED;
}

static GstFlowReturn pump_software(SlintMpp *s,const AVPacket *packet)
{
    gboolean sent=FALSE;
    gint64 deadline=g_get_monotonic_time()+1500000;
    for(;;){
        if(GST_PAD_IS_FLUSHING(GST_VIDEO_DECODER_SINK_PAD(s)))return GST_FLOW_FLUSHING;
        if(!sent){
            int r=avcodec_send_packet(s->codec,packet);
            if(!r)sent=TRUE;
            else if(r==AVERROR_EOF&&!packet)return GST_FLOW_OK;
            else if(r!=AVERROR(EAGAIN))return DECODE_FAILED;
        }
        int r=avcodec_receive_frame(s->codec,s->picture);
        if(!r){
            GstFlowReturn rc=output_picture(s,NULL,-1,NULL);
            av_frame_unref(s->picture);
            if(rc!=GST_FLOW_OK)return rc;
            deadline=g_get_monotonic_time()+1500000;
            continue;
        }
        if(r==AVERROR_EOF&&!packet)return GST_FLOW_OK;
        if(r!=AVERROR(EAGAIN))return DECODE_FAILED;
        if(sent&&packet)return GST_FLOW_OK;
        if(g_get_monotonic_time()>=deadline)return DECODE_FAILED;
        g_usleep(1000);
    }
}

static GstFlowReturn submit(SlintMpp *s,GstVideoCodecFrame *frame)
{
    if(s->waiting_sync && !GST_VIDEO_CODEC_FRAME_IS_SYNC_POINT(frame)){
        consumed(s,frame);
        gst_video_decoder_release_frame(DEC(s),gst_video_codec_frame_ref(frame));
        return GST_FLOW_OK;
    }
    s->waiting_sync=FALSE;
    gsize n=gst_buffer_get_size(frame->input_buffer);
    if(!n||n>SC_MAX_AU)return GST_FLOW_ERROR;
    if(s->peer)return pump_remote(s,frame);
    /* AV bitstream readers require padded input, which an arbitrary
     * GStreamer memory slice need not have. Only the compressed AU is copied. */
    AVPacket *pkt=av_packet_alloc();
    if(!pkt)return GST_FLOW_ERROR;
    GstFlowReturn rc=GST_FLOW_ERROR;
    if(av_new_packet(pkt,(int)n)>=0 && gst_buffer_extract(frame->input_buffer,0,pkt->data,n)==n){
        pkt->pts=((gint64)frame->system_frame_number+1)*1000;
        if(GST_VIDEO_CODEC_FRAME_IS_SYNC_POINT(frame))pkt->flags|=AV_PKT_FLAG_KEY;
        rc=pump_software(s,pkt);
    }
    av_packet_free(&pkt);
    return rc;
}

/* Replay only still-pending input when hardware setup failed lazily. If
 * display has already passed the key unit, wait for the next clean one. */
static GstFlowReturn fallback(SlintMpp *s)
{
    if(!s->peer)return GST_FLOW_ERROR;
    GST_WARNING_OBJECT(s,"RKMPP unavailable, switching to software");
    detach(s);
    if(!open_software(s))return GST_FLOW_ERROR;
    s->waiting_sync=TRUE;
    GList *frames=gst_video_decoder_get_frames(DEC(s));
    GstFlowReturn rc=GST_FLOW_OK;
    for(GList *p=frames;p && rc==GST_FLOW_OK;p=p->next)rc=submit(s,p->data);
    g_list_free_full(frames,(GDestroyNotify)gst_video_codec_frame_unref);
    return rc==DECODE_FAILED?GST_FLOW_ERROR:rc;
}

static GstFlowReturn handle_frame(GstVideoDecoder *dec,GstVideoCodecFrame *frame)
{
    SlintMpp *s=MPP(dec);
    /* The base decoder retains each compressed input until its matching
     * picture or release. Bound that queue even if a decoder stops producing. */
    gsize bytes=gst_buffer_get_size(frame->input_buffer);
    if(!bytes || bytes>SC_MAX_AU || bytes>MAX_PENDING_BYTES-s->pending_bytes){
        gst_video_decoder_release_frame(dec,frame);
        return GST_FLOW_ERROR;
    }
    s->pending_bytes+=bytes;
    s->pending++;
    GstFlowReturn rc=(s->codec||s->peer)?submit(s,frame):GST_FLOW_NOT_NEGOTIATED;
    gst_video_codec_frame_unref(frame);
    if(rc==DECODE_FAILED || (rc==GST_FLOW_OK && s->pending>SC_MAX_PENDING))rc=fallback(s);
    return rc;
}

static gboolean flush(GstVideoDecoder *dec)
{
    SlintMpp *s=MPP(dec);
    s->catchup=0;
    if(s->codec)avcodec_flush_buffers(s->codec);
    s->pending=s->pending_bytes=0;
    s->waiting_sync=FALSE;
    if(s->peer){
        SlintCodecMsg msg={.op=SC_FLUSH};
        if(!request(s->peer,&msg,NULL)||!receive_reply(s->peer,&msg,NULL)){
            detach(s);
            return open_software(s);
        }
    }
    return TRUE;
}

static GstFlowReturn finish(GstVideoDecoder *dec)
{
    SlintMpp *s=MPP(dec);
    if(!(s->peer||s->codec) || !s->pending)return GST_FLOW_OK;
    GstFlowReturn rc=s->peer?pump_remote(s,NULL):pump_software(s,NULL);
    if(rc==DECODE_FAILED){
        rc=fallback(s);
        if(rc==GST_FLOW_OK)rc=pump_software(s,NULL);
    }
    /* Codec headers and discarded access units may have no output. */
    if(rc==GST_FLOW_OK){
        GstVideoCodecFrame *frame;
        while((frame=gst_video_decoder_get_oldest_frame(dec)))
            gst_video_decoder_release_frame(dec,frame);
        s->pending=s->pending_bytes=0;
    }
    return rc==DECODE_FAILED?GST_FLOW_ERROR:rc;
}

static GstFlowReturn drain(GstVideoDecoder *dec)
{
    GstFlowReturn rc=finish(dec);
    return flush(dec)?rc:GST_FLOW_ERROR;
}

static gboolean set_format(GstVideoDecoder *dec,GstVideoCodecState *state)
{
    SlintMpp *s=MPP(dec);
    if(!video_size_ok(state->info.width,state->info.height))return FALSE;
    if(finish(dec)!=GST_FLOW_OK)return FALSE;
    detach(s);
    avcodec_free_context(&s->codec);
    if(s->input)gst_video_codec_state_unref(s->input);
    s->input=gst_video_codec_state_ref(state);
    gst_video_info_init(&s->output);
    s->conversion.disabled=FALSE;
    s->hevc=gst_structure_has_name(gst_caps_get_structure(state->caps,0),"video/x-h265");
    s->waiting_sync=FALSE;
    if(g_strcmp0(g_getenv("SLINT_MPP_SOFTWARE"),"1") && connect_worker(s))return TRUE;
    return open_software(s);
}

static gboolean start(GstVideoDecoder *dec)
{
    SlintMpp *s=MPP(dec);
    if(geteuid()==0)return FALSE; /* never decode web content in the launcher */
    s->picture=av_frame_alloc();
    if(!s->picture)return FALSE;
    s->allocator=gst_dmabuf_allocator_new();
    conversion_init(&s->conversion);
    s->copy_only=!g_strcmp0(g_getenv("SLINT_MPP_COPY"),"1");
    s->hardware=s->software=s->direct=0;
    s->pending=s->pending_bytes=s->reported=0;
    s->stats=open_stats();
    return TRUE;
}

static gboolean stop(GstVideoDecoder *dec)
{
    SlintMpp *s=MPP(dec);
    report(s,TRUE);
    if(s->stats>=0){close(s->stats);s->stats=-1;}
    av_frame_free(&s->picture);
    detach(s);
    avcodec_free_context(&s->codec);
    if(s->input){gst_video_codec_state_unref(s->input);s->input=NULL;}
    g_free(s->conversion.scratch);
    if(s->conversion.lib)dlclose(s->conversion.lib);
    s->conversion=(Conversion){0};
    gst_clear_object(&s->allocator);
    return TRUE;
}

static void slint_mpp_init(SlintMpp *s)
{
    s->stats=-1;
    gst_video_decoder_set_packetized(DEC(s),TRUE);
    gst_video_decoder_set_needs_format(DEC(s),TRUE);
}

static void slint_mpp_class_init(SlintMppClass *klass)
{
    GstVideoDecoderClass *v=GST_VIDEO_DECODER_CLASS(klass);
    v->start=start;
    v->stop=stop;
    v->set_format=set_format;
    v->decide_allocation=allocation;
    v->handle_frame=handle_frame;
    v->flush=flush;
    v->drain=drain;
    v->finish=finish;
    static GstStaticPadTemplate src=GST_STATIC_PAD_TEMPLATE("src",GST_PAD_SRC,GST_PAD_ALWAYS,
        GST_STATIC_CAPS("video/x-raw, format=(string){NV12,BGRx,BGRA}, width=(int)[32,2560], height=(int)[32,2560]"));
    gst_element_class_add_static_pad_template(GST_ELEMENT_CLASS(klass),&src);
}

typedef struct { SlintMpp parent; } SlintH264;
typedef struct { SlintMppClass parent; } SlintH264Class;
typedef struct { SlintMpp parent; } SlintH265;
typedef struct { SlintMppClass parent; } SlintH265Class;
G_DEFINE_TYPE(SlintH264,slint_h264,slint_mpp_get_type())
G_DEFINE_TYPE(SlintH265,slint_h265,slint_mpp_get_type())
static void slint_h264_init(SlintH264 *s){(void)s;}
static void slint_h265_init(SlintH265 *s){(void)s;}

static void slint_h264_class_init(SlintH264Class *klass)
{
    static GstStaticPadTemplate sink=GST_STATIC_PAD_TEMPLATE("sink",GST_PAD_SINK,GST_PAD_ALWAYS,
        GST_STATIC_CAPS("video/x-h264, alignment=(string)au, stream-format=(string){avc,avc3,byte-stream}, "
                        "profile=(string){constrained-baseline,baseline,main,high,constrained-high,progressive-high}"));
    GstElementClass *e=GST_ELEMENT_CLASS(klass);
    gst_element_class_set_static_metadata(e,"Slint RKMPP H.264 decoder","Codec/Decoder/Video/Hardware",
        "H.264 access units to linear NV12","SlintMac OS");
    gst_element_class_add_static_pad_template(e,&sink);
}

static void slint_h265_class_init(SlintH265Class *klass)
{
    static GstStaticPadTemplate sink=GST_STATIC_PAD_TEMPLATE("sink",GST_PAD_SINK,GST_PAD_ALWAYS,
        GST_STATIC_CAPS("video/x-h265, alignment=(string)au, stream-format=(string){hvc1,hev1,byte-stream}, "
                        "profile=(string){main,main-still-picture}"));
    GstElementClass *e=GST_ELEMENT_CLASS(klass);
    gst_element_class_set_static_metadata(e,"Slint RKMPP HEVC decoder","Codec/Decoder/Video/Hardware",
        "HEVC access units to linear NV12","SlintMac OS");
    gst_element_class_add_static_pad_template(e,&sink);
}

static gboolean plugin_init(GstPlugin *plugin)
{
    GST_DEBUG_CATEGORY_INIT(slint_mpp_debug,"slintmpp",0,"Slint RKMPP video decoders");
    return gst_element_register(plugin,"slintmpph264dec",GST_RANK_PRIMARY+32,slint_h264_get_type()) &&
           gst_element_register(plugin,"slintmpph265dec",GST_RANK_PRIMARY+32,slint_h265_get_type());
}

GST_PLUGIN_DEFINE(GST_VERSION_MAJOR,GST_VERSION_MINOR,slintmpp,
    "Slint RKMPP browser decoders",plugin_init,"1.1",GST_LICENSE_UNKNOWN,"SlintMac OS","SlintMac OS")

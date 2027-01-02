/* Browser-only AV1 software decoder. GStreamer supplies complete OBUs,
 * handles the clock and owns the output buffers. No hardware handles. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <dav1d/dav1d.h>
#include <gst/video/gstvideodecoder.h>
#include <gst/video/video.h>

#define PACKAGE "slintdav1d"
#define AV1(d) ((SlintAv1 *)(d))
#define DEC(s) GST_VIDEO_DECODER(s)
#define CONVERT_FAILED GST_FLOW_CUSTOM_ERROR_1
GST_DEBUG_CATEGORY_STATIC(slint_av1_debug);
#define GST_CAT_DEFAULT slint_av1_debug
enum { MAX_PIXELS=2560*1440, MAX_PACKET=12*1024*1024,
       MAX_BYTES=32*1024*1024, MAX_PENDING=32 };

/* Optional libyuv ABI. I420 remains available without the library. */
typedef struct {
    void *lib;
    int (*rgb)(const guint8 *,int,const guint8 *,int,const guint8 *,int,
               guint8 *,int,const void *,int,int);
    int (*scale)(const guint8 *,int,const guint8 *,int,const guint8 *,int,int,int,
                 guint8 *,int,guint8 *,int,guint8 *,int,int,int,int);
    const void *matrix;
    guint8 *scratch;
    gboolean disabled;
    int w,h,bpc;
    guint32 color;
} Conversion;

typedef struct {
    GstVideoDecoder parent;
    Dav1dContext *ctx;
    GstVideoCodecState *input;
    GstVideoInfo output;
    Conversion conversion;
    gsize bytes;
    guint pending,late;
    gboolean need_header;
    guint64 pictures,dropped;
    int stats;
    gint64 reported;
} SlintAv1;
typedef struct { GstVideoDecoderClass parent; } SlintAv1Class;
G_DEFINE_TYPE(SlintAv1,slint_av1,GST_TYPE_VIDEO_DECODER)

/* The browser creates the private file before starting WebKit. Never
 * create a path, follow a symlink or wait on a pipe in the decoding thread. */
static int open_stats(void)
{
    const char *path=g_getenv("SLINT_BROWSER_STATS");
    if(!path || !g_str_has_prefix(path,"/run/") || !g_str_has_suffix(path,"/stats") ||
       strstr(path,"/../"))return -1;
    int fd=open(path,O_WRONLY|O_APPEND|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK);
    if(fd<0)return -1;
    struct stat st;
    if(fstat(fd,&st) || !S_ISREG(st.st_mode) || st.st_uid!=geteuid() ||
       st.st_nlink!=1 || (st.st_mode&0077)){
        close(fd);
        return -1;
    }
    return fd;
}

static void report(SlintAv1 *s,gboolean final)
{
    if(s->stats<0 || !s->pictures || !s->output.width)return;
    gint64 now=g_get_monotonic_time();
    if(!final && s->reported && now-s->reported<G_USEC_PER_SEC)return;
    s->reported=now;
    struct stat st;
    if(!fstat(s->stats,&st) && st.st_size>256*1024 && ftruncate(s->stats,0)){
        close(s->stats);s->stats=-1;return;
    }
    char line[160];
    int n=g_snprintf(line,sizeof line,"%"G_GINT64_FORMAT" %d 1 %d %d 0 %"G_GUINT64_FORMAT" 0\n",
                     now,(int)getpid(),s->conversion.w,s->conversion.h,s->pictures);
    if(n<=0 || n>=(int)sizeof line || write(s->stats,line,n)!=n){
        close(s->stats);
        s->stats=-1;
    }
}

static gboolean valid_size(int w,int h)
{
    return w>0 && h>0 && w<=2560 && h<=2560 && w*h<=MAX_PIXELS;
}

static void consumed(SlintAv1 *s,GstVideoCodecFrame *f)
{
    gsize n=gst_buffer_get_size(f->input_buffer);
    s->bytes-=MIN(n,s->bytes);
    if(s->pending)s->pending--;
}

/* AV1 pictures are returned in presentation order. A frame-aligned
 * parser can emit invisible references or sequence headers separately.
 * Retire those inputs when the next visible unit is returned. */
static void retire(SlintAv1 *s,GstVideoCodecFrame *until)
{
    while(s->pending){
        GstVideoCodecFrame *f=gst_video_decoder_get_oldest_frame(DEC(s));
        if(!f)break;
        if(until && (gint32)(until->system_frame_number-f->system_frame_number)<=0){
            gst_video_codec_frame_unref(f);
            break;
        }
        consumed(s,f);
        gst_video_decoder_release_frame(DEC(s),f);
    }
}

static void conversion_init(Conversion *c)
{
    if(g_strcmp0(g_getenv("SLINT_DAV1D_RGB"),"1"))return;
    c->lib=dlopen("libyuv.so.0",RTLD_NOW|RTLD_LOCAL);
    if(!c->lib)return;
    c->rgb=dlsym(c->lib,"I420ToARGBMatrix");
    if(!g_strcmp0(g_getenv("SLINT_DAV1D_720"),"1"))c->scale=dlsym(c->lib,"I420Scale");
}

static const void *matrix_for(Conversion *c,const Dav1dSequenceHeader *hdr)
{
    if(c->disabled || !c->rgb || c->bpc!=8 || !hdr || !hdr->color_description_present)
        return NULL;
    if(hdr->mtrx==DAV1D_MC_BT709)
        return dlsym(c->lib,hdr->color_range?"kYuvF709Constants":"kYuvH709Constants");
    if(hdr->mtrx==DAV1D_MC_BT601 || hdr->mtrx==DAV1D_MC_BT470BG)
        return dlsym(c->lib,hdr->color_range?"kYuvJPEGConstants":"kYuvI601Constants");
    return NULL;
}

static gboolean negotiate(SlintAv1 *s,GstVideoFormat fmt,int w,int h,const Dav1dSequenceHeader *hdr)
{
    GstVideoCodecState *out=gst_video_decoder_set_output_state(DEC(s),fmt,w,h,s->input);
    if(!out)return FALSE;
    if(hdr){
        GstVideoColorimetry *color=&out->info.colorimetry;
        color->range=GST_VIDEO_COLOR_RANGE_0_255;
        color->matrix=GST_VIDEO_COLOR_MATRIX_RGB;
        color->primaries=gst_video_color_primaries_from_iso(hdr->pri);
        color->transfer=gst_video_transfer_function_from_iso(hdr->trc);
        out->info.chroma_site=GST_VIDEO_CHROMA_SITE_UNKNOWN;
    }
    s->output=out->info;
    gst_video_codec_state_unref(out);
    if(!gst_video_decoder_negotiate(DEC(s))){gst_video_info_init(&s->output);return FALSE;}
    GST_INFO_OBJECT(s,"source=%dx%d output=%dx%d %s",s->conversion.w,s->conversion.h,
                    w,h,gst_video_format_to_string(fmt));
    return TRUE;
}

static gboolean configure(SlintAv1 *s,const Dav1dPicture *p)
{
    if(!valid_size(p->p.w,p->p.h) || p->p.layout!=DAV1D_PIXEL_LAYOUT_I420 ||
       (p->p.bpc!=8 && p->p.bpc!=10))return FALSE;
    Conversion *c=&s->conversion;
    const Dav1dSequenceHeader *hdr=p->seq_hdr;
    guint32 color=hdr && hdr->color_description_present?
        (guint32)hdr->mtrx | (guint32)hdr->color_range<<8 |
        (guint32)hdr->pri<<16 | (guint32)hdr->trc<<24:0;
    if(s->output.width && c->w==p->p.w && c->h==p->p.h && c->bpc==p->p.bpc &&
       c->color==color && !gst_pad_check_reconfigure(GST_VIDEO_DECODER_SRC_PAD(s)))return TRUE;
    c->w=p->p.w;c->h=p->p.h;c->bpc=p->p.bpc;c->color=color;
    c->matrix=matrix_for(c,hdr);
    /* The TV fast path only won when scaling. Leave other sizes to the
     * sink, including full-size RGB if the scaler is unavailable. */
    gboolean reduce=c->scale && c->w>=1920 && c->h>=1080 && c->w*9==c->h*16;
    if(!reduce && !g_strcmp0(g_getenv("SLINT_DAV1D_720"),"1"))c->matrix=NULL;
    if(c->matrix){
        int w=reduce?1280:c->w,h=reduce?720:c->h;
        const GstVideoFormat formats[]={GST_VIDEO_FORMAT_BGRx,GST_VIDEO_FORMAT_BGRA};
        for(guint i=0;i<G_N_ELEMENTS(formats);i++){
            GstCaps *filter=gst_caps_new_simple("video/x-raw","format",G_TYPE_STRING,
                gst_video_format_to_string(formats[i]),"width",G_TYPE_INT,w,"height",G_TYPE_INT,h,NULL);
            GstCaps *allowed=gst_pad_peer_query_caps(GST_VIDEO_DECODER_SRC_PAD(s),filter);
            gboolean ok=allowed && !gst_caps_is_empty(allowed);
            if(allowed)gst_caps_unref(allowed);
            gst_caps_unref(filter);
            if(ok && negotiate(s,formats[i],w,h,hdr))return TRUE;
        }
        c->matrix=NULL;
    }
    GstVideoFormat fmt=c->bpc==8?GST_VIDEO_FORMAT_I420:GST_VIDEO_FORMAT_I420_10LE;
    return negotiate(s,fmt,c->w,c->h,NULL);
}

/* On little-endian ARM libyuv ARGB writes B,G,R,255. Only the optional
 * 720p path needs scratch space, allocated once per decoder. */
static GstFlowReturn convert_picture(SlintAv1 *s,GstVideoCodecFrame *f,const Dav1dPicture *p)
{
    Conversion *c=&s->conversion;
    const guint8 *y=p->data[0],*u=p->data[1],*v=p->data[2];
    if(!y || !u || !v || p->stride[0]<c->w || p->stride[1]<(c->w+1)/2 ||
       p->stride[0]>G_MAXINT || p->stride[1]>G_MAXINT)return CONVERT_FAILED;
    int ys=p->stride[0],cs=p->stride[1],w=s->output.width,h=s->output.height;
    if(w!=c->w){
        if(!c->scale || w!=1280 || h!=720)return CONVERT_FAILED;
        if(!c->scratch)c->scratch=g_try_malloc(1280*720*3/2);
        if(!c->scratch)return CONVERT_FAILED;
        guint8 *sy=c->scratch,*su=sy+w*h,*sv=su+w*h/4;
        if(c->scale(y,ys,u,cs,v,cs,c->w,c->h,sy,w,su,w/2,sv,w/2,w,h,2))return CONVERT_FAILED;
        y=sy;u=su;v=sv;ys=w;cs=w/2;
    }
    GstFlowReturn rc=gst_video_decoder_allocate_output_frame(DEC(s),f);
    if(rc!=GST_FLOW_OK)return rc;
    GstVideoFrame dst;
    if(!gst_video_frame_map(&dst,&s->output,f->output_buffer,GST_MAP_WRITE))return CONVERT_FAILED;
    guint8 *out=GST_VIDEO_FRAME_PLANE_DATA(&dst,0);
    int stride=GST_VIDEO_FRAME_PLANE_STRIDE(&dst,0);
    if(stride<w*4 || c->rgb(y,ys,u,cs,v,cs,out,stride,c->matrix,w,h))rc=CONVERT_FAILED;
    gst_video_frame_unmap(&dst);
    return rc;
}

/* Copy directly to the negotiated pool. Do not copy the decoder's edge
 * padding into a differently aligned buffer or hold references in WebKit. */
static GstFlowReturn copy_picture(SlintAv1 *s,GstVideoCodecFrame *f,const Dav1dPicture *p)
{
    GstFlowReturn rc=gst_video_decoder_allocate_output_frame(DEC(s),f);
    if(rc!=GST_FLOW_OK)return rc;
    GstVideoFrame dst;
    if(!gst_video_frame_map(&dst,&s->output,f->output_buffer,GST_MAP_WRITE))return GST_FLOW_ERROR;
    for(int i=0;i<3;i++){
        int n=(i?(p->p.w+1)/2:p->p.w)*(p->p.bpc==8?1:2);
        int rows=i?(p->p.h+1)/2:p->p.h;
        const guint8 *src=p->data[i];
        guint8 *out=GST_VIDEO_FRAME_PLANE_DATA(&dst,i);
        ptrdiff_t pitch=p->stride[i!=0];
        int stride=GST_VIDEO_FRAME_PLANE_STRIDE(&dst,i);
        if(!src || pitch<n || stride<n){rc=GST_FLOW_ERROR;break;}
        if(pitch==n && stride==n)memcpy(out,src,(gsize)n*rows);
        else for(int j=0;j<rows;j++)memcpy(out+j*stride,src+j*pitch,n);
    }
    gst_video_frame_unmap(&dst);
    return rc;
}

static GstFlowReturn output(SlintAv1 *s,const Dav1dPicture *p)
{
    GstVideoDecoder *dec=DEC(s);
    if(p->m.timestamp<=0 || p->m.timestamp>(int64_t)G_MAXUINT32+1)return GST_FLOW_ERROR;
    GstVideoCodecFrame *f=gst_video_decoder_get_frame(dec,(gint)(p->m.timestamp-1));
    if(!f)return GST_FLOW_ERROR;
    retire(s,f);
    consumed(s,f);
    /* Always decode AV1 references. Save the copy and software compositor
     * cost only when QoS says this output is already late. */
    if(!GST_VIDEO_CODEC_FRAME_IS_SYNC_POINT(f) && s->late<4 &&
       gst_video_decoder_get_max_decode_time(dec,f)<-40000000LL){
        s->late++;s->dropped++;
        return gst_video_decoder_drop_frame(dec,f);
    }
    s->late=0;
    GstFlowReturn rc=GST_FLOW_NOT_NEGOTIATED;
    if(configure(s,p)){
        rc=s->conversion.matrix?convert_picture(s,f,p):copy_picture(s,f,p);
        if(rc==CONVERT_FAILED){
            gst_clear_buffer(&f->output_buffer);
            s->conversion.disabled=TRUE;
            gst_video_info_init(&s->output);
            rc=configure(s,p)?copy_picture(s,f,p):GST_FLOW_NOT_NEGOTIATED;
        }
    }
    if(rc!=GST_FLOW_OK){
        gst_video_decoder_release_frame(dec,f);
        return rc;
    }
    rc=gst_video_decoder_finish_frame(dec,f);
    if(rc==GST_FLOW_OK){s->pictures++;report(s,FALSE);}
    return rc;
}

/* Pull once per accepted temporal unit to retain frame parallelism.
 * If dav1d is full, consume its previous output before retrying the same
 * packet. For EOS, drain all delayed pictures through the first EAGAIN. */
static GstFlowReturn pump(SlintAv1 *s,Dav1dData *data)
{
    for(int i=0;i<=MAX_PENDING;i++){
        if(GST_PAD_IS_FLUSHING(GST_VIDEO_DECODER_SINK_PAD(s)))return GST_FLOW_FLUSHING;
        int sent=data?dav1d_send_data(s->ctx,data):0;
        if(sent<0 && sent!=DAV1D_ERR(EAGAIN))return GST_FLOW_ERROR;
        Dav1dPicture p={0};
        int got=dav1d_get_picture(s->ctx,&p);
        if(got==DAV1D_ERR(EAGAIN)){
            if(!sent)return GST_FLOW_OK;
            continue;
        }
        if(got<0)return GST_FLOW_ERROR;
        GstFlowReturn rc=output(s,&p);
        dav1d_picture_unref(&p);
        if(rc!=GST_FLOW_OK || (data && !sent))return rc;
    }
    return GST_FLOW_ERROR;
}

static GstFlowReturn handle_frame(GstVideoDecoder *dec,GstVideoCodecFrame *f)
{
    SlintAv1 *s=AV1(dec);
    GstBuffer *buf=f->input_buffer;
    gsize n=gst_buffer_get_size(buf),prefix=0;
    GstBuffer *config=s->input?s->input->codec_data:NULL;
    /* ISO BMFF av1C has four configuration bytes, followed by optional
     * configOBUs. A seek flushes the sequence header inside dav1d. */
    if(s->need_header && config){
        gsize size=gst_buffer_get_size(config);
        guint8 marker;
        if(size>4 && size<=1024*1024 && gst_buffer_extract(config,0,&marker,1)==1 &&
           marker==0x81)prefix=size-4;
    }
    Dav1dData data={0};
    if(!s->ctx || !n || n>MAX_PACKET || n>MAX_BYTES-s->bytes || s->pending>=MAX_PENDING)
        goto invalid;
    guint8 *bytes=dav1d_data_create(&data,n+prefix);
    if(!bytes || (prefix && gst_buffer_extract(config,4,bytes,prefix)!=prefix) ||
       gst_buffer_extract(buf,0,bytes+prefix,n)!=n)goto invalid;
    s->need_header=FALSE;
    /* Pass an opaque tag, not a guessed clock time. GStreamer retains the
     * matching real PTS, duration, clipping and segment information. */
    data.m.timestamp=(int64_t)f->system_frame_number+1;
    s->pending++;
    s->bytes+=n;
    gst_video_codec_frame_unref(f);
    GstFlowReturn rc=pump(s,&data);
    dav1d_data_unref(&data);
    return rc;
invalid:
    dav1d_data_unref(&data);
    gst_video_decoder_release_frame(dec,f);
    return GST_FLOW_ERROR;
}

static GstFlowReturn finish(GstVideoDecoder *dec)
{
    SlintAv1 *s=AV1(dec);
    if(!s->ctx || !s->pending)return GST_FLOW_OK;
    GstFlowReturn rc=pump(s,NULL);
    if(rc==GST_FLOW_OK)retire(s,NULL);
    return rc;
}

static gboolean flush(GstVideoDecoder *dec)
{
    SlintAv1 *s=AV1(dec);
    if(s->ctx)dav1d_flush(s->ctx);
    s->pending=s->bytes=s->late=0;
    s->need_header=TRUE;
    return TRUE;
}

static gboolean set_format(GstVideoDecoder *dec,GstVideoCodecState *input)
{
    SlintAv1 *s=AV1(dec);
    if(input->info.width && input->info.height &&
       !valid_size(input->info.width,input->info.height))return FALSE;
    if(input->codec_data && gst_buffer_get_size(input->codec_data)>1024*1024)return FALSE;
    if(finish(dec)!=GST_FLOW_OK)return FALSE;
    if(s->input)gst_video_codec_state_unref(s->input);
    s->input=gst_video_codec_state_ref(input);
    gst_video_info_init(&s->output);
    s->conversion.disabled=FALSE;
    return flush(dec);
}

static gboolean start(GstVideoDecoder *dec)
{
    SlintAv1 *s=AV1(dec);
    Dav1dSettings cfg;
    dav1d_default_settings(&cfg);
    cfg.n_threads=MIN(g_get_num_processors(),3u);
    cfg.max_frame_delay=MIN(cfg.n_threads,2);
    cfg.frame_size_limit=MAX_PIXELS;
    cfg.all_layers=0;
    cfg.logger.callback=NULL;
    if(dav1d_open(&s->ctx,&cfg)<0)return FALSE;
    conversion_init(&s->conversion);
    s->pictures=s->dropped=s->reported=0;
    s->stats=open_stats();
    return TRUE;
}

static gboolean stop(GstVideoDecoder *dec)
{
    SlintAv1 *s=AV1(dec);
    report(s,TRUE);
    if(s->stats>=0){close(s->stats);s->stats=-1;}
    GST_INFO_OBJECT(s,"AV1 output=%"G_GUINT64_FORMAT" late=%"G_GUINT64_FORMAT,
                    s->pictures,s->dropped);
    if(s->ctx)dav1d_close(&s->ctx);
    if(s->input){gst_video_codec_state_unref(s->input);s->input=NULL;}
    g_free(s->conversion.scratch);
    if(s->conversion.lib)dlclose(s->conversion.lib);
    s->conversion=(Conversion){0};
    s->pending=s->bytes=0;
    return TRUE;
}

static void slint_av1_init(SlintAv1 *s)
{
    s->stats=-1;
    gst_video_decoder_set_packetized(DEC(s),TRUE);
    gst_video_decoder_set_needs_format(DEC(s),TRUE);
}

static void slint_av1_class_init(SlintAv1Class *klass)
{
    GstVideoDecoderClass *d=GST_VIDEO_DECODER_CLASS(klass);
    GstElementClass *e=GST_ELEMENT_CLASS(klass);
    d->start=start;d->stop=stop;d->set_format=set_format;d->handle_frame=handle_frame;
    d->flush=flush;d->finish=finish;d->drain=finish;
    static GstStaticPadTemplate sink=GST_STATIC_PAD_TEMPLATE("sink",GST_PAD_SINK,GST_PAD_ALWAYS,
        GST_STATIC_CAPS("video/x-av1, parsed=(boolean)true, stream-format=(string)obu-stream, "
                        "profile=(string)main, chroma-format=(string)4:2:0, "
                        "alignment=(string){tu,frame}, width=(int)[1,2560], height=(int)[1,2560]"));
    static GstStaticPadTemplate src=GST_STATIC_PAD_TEMPLATE("src",GST_PAD_SRC,GST_PAD_ALWAYS,
        GST_STATIC_CAPS("video/x-raw, format=(string){I420,I420_10LE,BGRx,BGRA}, "
                        "width=(int)[1,2560], height=(int)[1,2560]"));
    gst_element_class_set_static_metadata(e,"Slint dav1d AV1 decoder","Codec/Decoder/Video",
        "Parsed AV1 temporal units to planar 4:2:0 or RGB","SlintMac OS");
    gst_element_class_add_static_pad_template(e,&sink);
    gst_element_class_add_static_pad_template(e,&src);
}

static gboolean plugin_init(GstPlugin *plugin)
{
    GST_DEBUG_CATEGORY_INIT(slint_av1_debug,"slintdav1d",0,"Slint AV1 decoder");
    return gst_element_register(plugin,"slintdav1ddec",GST_RANK_NONE,slint_av1_get_type());
}

GST_PLUGIN_DEFINE(GST_VERSION_MAJOR,GST_VERSION_MINOR,slintdav1d,
    "Slint browser AV1 fallback",plugin_init,"1.1",GST_LICENSE_UNKNOWN,PACKAGE,"SlintMac OS")

/* LinkPad WebRTC receiver. Launch unprivileged, one process per approved
 * connection. No listener, storage or signaling URLs. Parent owns the HTTPS
 * session and hands off KMS only after a decoded 'frame' event. */
#ifndef GST_USE_UNSTABLE_API
#define GST_USE_UNSTABLE_API
#endif
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <stdatomic.h>
#include <glib-unix.h>
#include <gst/gst.h>
#include <gst/app/gstappsink.h>
#include <gst/sdp/sdp.h>
#include <gst/webrtc/webrtc.h>
#include <gst/video/video-event.h>
#include <json-glib/json-glib.h>
#include "rklink_mpp.h"
#include "rklink_timing.h"
#include "rkdisplay.h"
#ifdef RKLINK
static struct {int pending,fd,height,patch;} bar;
static struct {int pending,x,y,touch;} cursor;
typedef struct {int pending,x,y,w,h;} Highlight;
static Highlight highlight;
typedef struct {int id,x,y,w,h;} CropCommand;
static CropCommand crop;
static guint flash_timeout,contact_timeout;
#endif

static GMainLoop *loop;
static GstElement *pipeline,*rtc,*depay;
static GstElement *jitter;
static GMutex jitter_lock;
static GstWebRTCDataChannel *channel,*motion;
static GMutex channel_lock;
static Decoder decoder;
static GThread *output_thread,*screen_thread;
static GMutex screen_lock;
static GCond wake,first_input;
static AVFrame *latest;
static int brightness;
static atomic_int stopping,failed,showing;
static atomic_uint submitted,decoded,shown,dropped;
static atomic_uint rtp_received;
static unsigned refreshes;
static atomic_long decode_us,present_us,last_packet_us;
static gint64 offer_time;
static GString *input;

#ifdef RKLINK
/* Keep touches and the plane intact when the WebRTC encoder adapts size
 * without changing the actual destination on the panel. */
static int view_height(int w,int h)
{
    return MIN(1536,(int)(2048.*h/w+.5))&~1;
}

static gboolean clear_highlight(gpointer unused)
{
    (void)unused;
    flash_timeout=0;
    g_mutex_lock(&screen_lock);
    highlight=(Highlight){.pending=1};
    g_cond_signal(&wake);
    g_mutex_unlock(&screen_lock);
    return G_SOURCE_REMOVE;
}

static void point_update(int x,int y,int touch)
{
    g_mutex_lock(&screen_lock);
    cursor.x=x; cursor.y=y; cursor.touch=touch; cursor.pending=1;
    g_cond_signal(&wake);
    g_mutex_unlock(&screen_lock);
}

static gboolean clear_contact(gpointer unused)
{
    (void)unused;
    contact_timeout=0;
    point_update(-1,-1,1);
    return G_SOURCE_REMOVE;
}
#endif

/* Every event takes a single stdio lock. Never forward arbitrary datachannel
 * text as an event name or a second JSON line. */
static void event_value(const char *event,const char *field,JsonNode *value)
{
    char *text=json_to_string(value,FALSE);
    printf("{\"event\":\"%s\",\"%s\":%s}\n",event,field,text);
    g_free(text);
}

static gboolean stop(gpointer unused)
{
    (void)unused;
    g_main_loop_quit(loop);
    return G_SOURCE_REMOVE;
}

static void fail(const char *reason)
{
    if(stopping || atomic_exchange(&failed,1)) return;
    printf("{\"event\":\"error\",\"reason\":\"%s\"}\n",reason);
    g_idle_add(stop,NULL);
}

static GstFlowReturn sample(GstAppSink *sink,gpointer unused)
{
    (void)unused;
    GstSample *s=gst_app_sink_pull_sample(sink);
    if(!s) return GST_FLOW_EOS;
    GstBuffer *b=gst_sample_get_buffer(s);
    GstCaps *caps=gst_sample_get_caps(s);
    const GstStructure *format=caps ? gst_caps_get_structure(caps,0) : NULL;
    GstMapInfo bytes;
    int w=0,h=0,rc=-1;
    if(format && gst_structure_get_int(format,"width",&w) &&
       gst_structure_get_int(format,"height",&h) && valid_size(w,h) &&
       b && gst_buffer_map(b,&bytes,GST_MAP_READ)){
        /* decoder_submit stamps the frame PTS on this same clock, after
         * this store. A higher timestamp thus implies a different AU. */
        last_packet_us=g_get_monotonic_time();
        rc=decoder_submit(&decoder,bytes.data,bytes.size);
        gst_buffer_unmap(b,&bytes);
    }
    gst_sample_unref(s);
    if(rc){ fail(valid_size(w,h) ? "mpp-input" : "video-size"); return GST_FLOW_ERROR; }
    if(!submitted){
        g_mutex_lock(&screen_lock);
        submitted++;
        g_cond_signal(&first_input);
        g_mutex_unlock(&screen_lock);
    }else submitted++;
    return GST_FLOW_OK;
}

static gpointer output_worker(gpointer unused)
{
    (void)unused;
    int w=0,h=0;
    AVFrame *f=av_frame_alloc();
    if(!f){ fail("memory"); return NULL; }
    g_mutex_lock(&screen_lock);
    while(!stopping && !submitted) g_cond_wait(&first_input,&screen_lock);
    g_mutex_unlock(&screen_lock);
    while(!stopping){
        int rc=decoder_read(&decoder,f);
        if(rc<0){ fail("mpp-output"); break; }
        if(!rc) continue;
        decode_us=g_get_monotonic_time()-f->pts;
        decoded++;
        if(w!=f->width || h!=f->height){
#ifdef RKLINK
            if(!w || view_height(w,h)!=view_height(f->width,f->height)){
                g_mutex_lock(&screen_lock);
                cursor.pending=highlight.pending=0;
                g_mutex_unlock(&screen_lock);
            }
#endif
            w=f->width; h=f->height;
            printf("{\"event\":\"frame\",\"width\":%d,\"height\":%d}\n",w,h);
        }
        g_mutex_lock(&screen_lock);
        if(latest->data[0]){ av_frame_unref(latest); dropped++; }
        av_frame_move_ref(latest,f);
        g_cond_signal(&wake);
        g_mutex_unlock(&screen_lock);
    }
    av_frame_free(&f);
    return NULL;
}

/* The network and hardware decoder never block behind vblank. Exactly one
 * decoded picture may wait here; older complete pictures are superseded. */
static gpointer screen_worker(gpointer unused)
{
    (void)unused;
#ifdef RKLINK
    gint64 last_commit=0;
#endif
    AVFrame *f=av_frame_alloc();
    if(!f || display_open(brightness)){ av_frame_free(&f); fail("kms-open"); return NULL; }
    while(!stopping){
        g_mutex_lock(&screen_lock);
#ifdef RKLINK
        gint64 overlay_until=0;
#endif
        while(!stopping && !latest->data[0]){
#ifdef RKLINK
            if(shown && (bar.pending || cursor.pending || highlight.pending || crop.id)){
                /* Batch pointer-only updates with video until ~3 ms before
                 * the next panel refresh. Don't queue two vblanks per tick. */
                if(bar.pending) break;
                if(!overlay_until){
                    gint64 vblank=display_previous_refresh(),now=g_get_monotonic_time();
                    if(vblank<=0 || vblank>now || now-vblank>=13400) break;
                    overlay_until=vblank+13400;
                }
                if(!g_cond_wait_until(&wake,&screen_lock,overlay_until)) break;
                continue;
            }
#endif
            g_cond_wait(&wake,&screen_lock);
        }
#ifdef RKLINK
        if(!stopping && !bar.pending && !crop.id && latest->data[0] && last_packet_us>latest->pts){
            gint64 deadline=rklink_burst_deadline(last_commit,g_get_monotonic_time(),
                                                   latest->pts,last_packet_us);
            while(deadline && !stopping && !bar.pending && !crop.id && last_packet_us>latest->pts){
                if(!g_cond_wait_until(&wake,&screen_lock,deadline)) break;
            }
        }
        int paint=bar.pending,source=bar.fd,bar_height=bar.height,patch=bar.patch,patched=-1;
        int move=cursor.pending,x=cursor.x,y=cursor.y,touch=cursor.touch;
        Highlight key=highlight;
        CropCommand view=crop;
        crop.id=0;
        highlight.pending=0;
        bar.pending=0;
        cursor.pending=0;
#endif
        if(!stopping && latest->data[0]) av_frame_move_ref(f,latest);
        g_mutex_unlock(&screen_lock);
        if(stopping) break;
#ifdef RKLINK
        /* One pending overlay commit suffices for key feedback and a header
         * change, even if the remote desktop sends no new video frame. */
        int batch=f->data[0]!=NULL || paint || view.id;
        int crop_ok=0;
        if(move) display_remote_cursor(x,y,touch,batch);
        if(key.pending && (!paint || patch)) display_remote_flash(key.x,key.y,key.w,key.h,batch);
        /* Panning a stationary desktop reuses the live MPP buffer. When a
         * picture is ready, combine the new source rectangle with its flip. */
        if(view.id){
            if(f->data[0]) display_remote_crop_stage(view.x,view.y,view.w,view.h);
            else crop_ok=!display_remote_crop(view.x,view.y,view.w,view.h);
        }
#endif
        if(f->data[0]){
            gint64 started=f->pts;
#ifdef RKLINK
            int rc=paint && patch ? display_remote_frame(f,source,bar_height,patch,&patched)
                                  : display_frame(f);
            if(view.id) crop_ok=!display_remote_crop_status();
#else
            int rc=display_frame(f);
#endif
            if(rc){ fail("kms-frame"); break; }
            present_us=g_get_monotonic_time()-started;
            if(++shown==1) puts("{\"event\":\"shown\",\"viewportV1\":true}");
        }
#ifdef RKLINK
        if(view.id) printf("{\"event\":\"crop\",\"id\":%d,\"ok\":%s}\n",
                           view.id,crop_ok?"true":"false");
        if(paint){
            int ok=patched<0 ? display_remote_bar(source,bar_height,patch)==0 : patched;
            printf("{\"event\":\"bar\",\"ok\":%s}\n",ok?"true":"false");
        }
        /* Preparing a bar's back buffer can finish well after vblank. */
        last_commit=paint && patched<0 ? 0 : g_get_monotonic_time();
#endif
    }
    display_close();
    av_frame_free(&f);
    return NULL;
}

static void opened(GstWebRTCDataChannel *dc,gpointer unused)
{
    (void)unused;
    char *label=NULL;
    g_object_get(dc,"label",&label,NULL);
    g_mutex_lock(&channel_lock);
    if(!channel && !g_strcmp0(label,"linkpad")){
        channel=g_object_ref(dc);
        puts("{\"event\":\"open\",\"motionV1\":true}");
    }else if(channel && !g_strcmp0(label,"linkpad-motion")){
        gboolean ordered=TRUE;
        gint retries=-1;
        g_object_get(dc,"ordered",&ordered,"max-retransmits",&retries,NULL);
        /* Optional, outbound only. Never accept control/heartbeat data here. */
        if(!motion && !ordered && !retries){
            motion=g_object_ref(dc);
            puts("{\"event\":\"motion\",\"ok\":true}");
        }
    }else fail("channel");
    g_mutex_unlock(&channel_lock);
    g_free(label);
}

static void closed(GstWebRTCDataChannel *dc,gpointer unused)
{
    (void)unused;
    g_mutex_lock(&channel_lock);
    if(dc==motion){
        g_clear_object(&motion);
        puts("{\"event\":\"motion\",\"ok\":false}");
    }else if(dc==channel) fail("disconnected");
    g_mutex_unlock(&channel_lock);
}

static void received(GstWebRTCDataChannel *dc,const char *text,gpointer unused)
{
    (void)unused;
    g_mutex_lock(&channel_lock);
    int main_channel=dc==channel;
    g_mutex_unlock(&channel_lock);
    if(!main_channel || !text || strlen(text)>16384) return;
    JsonNode *n=json_from_string(text,NULL);
    if(!n) return;
    if(JSON_NODE_HOLDS_OBJECT(n)) event_value("data","data",n);
    json_node_unref(n);
}

static void prepare_channel(GstElement *pc,GstWebRTCDataChannel *dc,gboolean local,gpointer unused)
{
    (void)pc; (void)unused;
    if(local) return;
    g_signal_connect(dc,"on-open",G_CALLBACK(opened),NULL);
    g_signal_connect(dc,"on-close",G_CALLBACK(closed),NULL);
    g_signal_connect(dc,"on-message-string",G_CALLBACK(received),NULL);
}

static void send_message(JsonNode *message)
{
    if(!message || !JSON_NODE_HOLDS_OBJECT(message)) return;
    g_mutex_lock(&channel_lock);
    GstWebRTCDataChannel *dc=channel ? g_object_ref(channel) : NULL;
    g_mutex_unlock(&channel_lock);
    if(!dc) return;
    char *data=json_to_string(message,FALSE);
    guint64 queued=0;
    g_object_get(dc,"buffered-amount",&queued,NULL);
    if(queued>65536 || strlen(data)>4096 ||
       !gst_webrtc_data_channel_send_string_full(dc,data,NULL)) fail("channel-send");
    g_free(data);
    g_object_unref(dc);
}

/* A stale move is disposable. Starts, periodic checkpoints, final coordinates,
 * cancel and all keyboard actions always use the ordered channel. */
static void send_motion(JsonNode *message)
{
    if(!message || !JSON_NODE_HOLDS_OBJECT(message)) return;
    JsonObject *obj=json_node_get_object(message);
    if(g_strcmp0(json_object_get_string_member_with_default(obj,"t",""),"finger") ||
       g_strcmp0(json_object_get_string_member_with_default(obj,"phase",""),"move")) return;
    g_mutex_lock(&channel_lock);
    GstWebRTCDataChannel *dc=motion ? g_object_ref(motion) : NULL;
    g_mutex_unlock(&channel_lock);
    if(!dc){ send_message(message); return; }
    guint64 queued=0;
    g_object_get(dc,"buffered-amount",&queued,NULL);
    if(queued<1024){
        char *data=json_to_string(message,FALSE);
        if(strlen(data)<=512 && !gst_webrtc_data_channel_send_string_full(dc,data,NULL))
            send_message(message);
        g_free(data);
    }
    g_object_unref(dc);
}

static void pad_added(GstElement *pc,GstPad *pad,gpointer unused)
{
    (void)pc; (void)unused;
    if(GST_PAD_DIRECTION(pad)!=GST_PAD_SRC) return;
    GstPad *target=gst_element_get_static_pad(depay,"sink");
    if(gst_pad_link(pad,target)!=GST_PAD_LINK_OK) fail("rtp-link");
    gst_object_unref(target);
}

static void new_transceiver(GstElement *pc,GstWebRTCRTPTransceiver *tr,gpointer unused)
{
    (void)pc; (void)unused;
    GstWebRTCKind kind;
    g_object_get(tr,"kind",&kind,NULL);
    if(kind==GST_WEBRTC_KIND_VIDEO){
        GstCaps *caps=gst_caps_from_string("application/x-rtp,media=video,"
            "encoding-name=H264,clock-rate=90000,packetization-mode=(string)1");
        g_object_set(tr,"direction",GST_WEBRTC_RTP_TRANSCEIVER_DIRECTION_RECVONLY,
                     "codec-preferences",caps,"do-nack",TRUE,NULL);
        gst_caps_unref(caps);
    }else if(kind==GST_WEBRTC_KIND_AUDIO){
        GstCaps *caps=gst_caps_from_string("application/x-rtp,media=audio,encoding-name=OPUS");
        g_object_set(tr,"direction",GST_WEBRTC_RTP_TRANSCEIVER_DIRECTION_INACTIVE,
                     "codec-preferences",caps,NULL);
        gst_caps_unref(caps);
    }
}

static gboolean bus_message(GstBus *bus,GstMessage *msg,gpointer unused)
{
    (void)bus; (void)unused;
    if(GST_MESSAGE_TYPE(msg)==GST_MESSAGE_ERROR){
        GError *e=NULL;
        gst_message_parse_error(msg,&e,NULL);
        fprintf(stderr,"rklink: %s %s %d\n",GST_OBJECT_NAME(msg->src),
                e ? g_quark_to_string(e->domain) : "unknown",e ? e->code : 0);
        g_clear_error(&e);
        fail("gstreamer");
    }else if(GST_MESSAGE_TYPE(msg)==GST_MESSAGE_EOS) fail("eos");
    return G_SOURCE_CONTINUE;
}

static void on_buffer(GstElement *bin,GstElement *jb,guint session,guint stream,gpointer user)
{
    (void)bin; (void)session; (void)stream; (void)user;
    /* Start after two consecutive RTP packets, without shrinking the
     * retransmit window. Never discard arbitrary H.264 fragments here. */
    g_object_set(jb,"faststart-min-packets",2u,NULL);
    g_mutex_lock(&jitter_lock);
    if(!jitter) jitter=gst_object_ref(jb);
    g_mutex_unlock(&jitter_lock);
}

static GstElement *current_buffer(void)
{
    g_mutex_lock(&jitter_lock);
    GstElement *jb=jitter ? gst_object_ref(jitter) : NULL;
    g_mutex_unlock(&jitter_lock);
    return jb;
}

static GstPadProbeReturn count_rtp(GstPad *pad,GstPadProbeInfo *info,gpointer unused)
{
    (void)pad; (void)info; (void)unused;
    atomic_fetch_add_explicit(&rtp_received,1,memory_order_relaxed);
    return GST_PAD_PROBE_OK;
}

static gboolean check_picture(gpointer unused)
{
    (void)unused;
    static struct rklink_repair repair;
    if(!shown || !depay || stopping) return G_SOURCE_CONTINUE;
    if(!rklink_request_picture(&repair,g_get_monotonic_time(),rtp_received,decoded))
        return G_SOURCE_CONTINUE;
    /* Fast local recovery before the slower track-reset fallback. Don't
     * replace the active capture track or reset ICE and input channels. */
    GstPad *sink=gst_element_get_static_pad(depay,"sink");
    if(sink){
        gst_pad_push_event(sink,gst_video_event_new_upstream_force_key_unit(
                                    GST_CLOCK_TIME_NONE,TRUE,++refreshes));
        gst_object_unref(sink);
    }
    return G_SOURCE_CONTINUE;
}

static int start_pipeline(const char *ip,int latency)
{
    if(!g_hostname_is_ip_address(ip)) return -1;
    GError *err=NULL;
    pipeline=gst_parse_launch("webrtcbin name=pc bundle-policy=max-bundle "
        "rtph264depay name=v request-keyframe=true wait-for-keyframe=true ! "
        "video/x-h264,stream-format=byte-stream,alignment=au ! "
        "h264parse config-interval=-1 ! video/x-h264,stream-format=byte-stream,alignment=au ! "
        "appsink name=s sync=false async=false enable-last-sample=false max-buffers=2", &err);
    if(err || !pipeline){ g_clear_error(&err); return -1; }
    rtc=gst_bin_get_by_name(GST_BIN(pipeline),"pc");
    depay=gst_bin_get_by_name(GST_BIN(pipeline),"v");
    GstElement *sink=gst_bin_get_by_name(GST_BIN(pipeline),"s");
    if(!rtc || !depay || !sink) return -1;
    GstPad *input_pad=gst_element_get_static_pad(depay,"sink");
    if(!input_pad) return -1;
    gst_pad_add_probe(input_pad,GST_PAD_PROBE_TYPE_BUFFER,count_rtp,NULL,NULL);
    gst_object_unref(input_pad);
    g_timeout_add(125,check_picture,NULL);
    GstAppSinkCallbacks cb={.new_sample=sample};
    gst_app_sink_set_callbacks(GST_APP_SINK(sink),&cb,NULL,NULL);
    gst_object_unref(sink);
    g_signal_connect(rtc,"pad-added",G_CALLBACK(pad_added),NULL);
    g_signal_connect(rtc,"prepare-data-channel",G_CALLBACK(prepare_channel),NULL);
    g_signal_connect(rtc,"on-new-transceiver",G_CALLBACK(new_transceiver),NULL);
    g_object_set(rtc,"latency",(guint)CLAMP(latency,5,150),NULL);
    GstElement *rtp=gst_bin_get_by_name(GST_BIN(rtc),"rtpbin");
    if(rtp){
        g_signal_connect(rtp,"new-jitterbuffer",G_CALLBACK(on_buffer),NULL);
        gst_object_unref(rtp);
    }
    GstWebRTCICE *ice=NULL;
    gboolean added=FALSE;
    g_object_get(rtc,"ice-agent",&ice,NULL);
    if(!ice) return -1;
    /* Only the authenticated interface belongs to this link. In particular
     * do not ask the LAN gateway for a public UDP mapping on a WG call. */
    GObject *nice=NULL;
    if(g_object_class_find_property(G_OBJECT_GET_CLASS(ice),"agent"))
        g_object_get(ice,"agent",&nice,NULL);
    if(!nice){ gst_object_unref(ice); return -1; }
    if(g_object_class_find_property(G_OBJECT_GET_CLASS(nice),"upnp"))
        g_object_set(nice,"upnp",FALSE,NULL);
    g_object_unref(nice);
    g_object_set(ice,"ice-tcp",FALSE,NULL);
    g_signal_emit_by_name(ice,"add-local-ip-address",ip,&added);
    gst_object_unref(ice);
    if(!added) return -1;
    GstBus *bus=gst_element_get_bus(pipeline);
    gst_bus_add_watch(bus,bus_message,NULL);
    gst_object_unref(bus);
    return gst_element_set_state(pipeline,GST_STATE_PLAYING)==GST_STATE_CHANGE_FAILURE ? -1:0;
}

/* Non-trickle signaling: LinkPad expects complete host/UDP candidates in the
 * answer. All blocking promises here run on the control thread, never in a
 * webrtcbin callback or a Slint thread. */
static int promise_ok(GstPromise *p)
{
    if(gst_promise_wait(p)!=GST_PROMISE_RESULT_REPLIED) return 0;
    const GstStructure *reply=gst_promise_get_reply(p);
    return !reply || !gst_structure_has_field(reply,"error");
}

static int set_description(const char *signal,GstWebRTCSessionDescription *description)
{
    GstPromise *p=gst_promise_new();
    g_signal_emit_by_name(rtc,signal,description,p);
    int ok=promise_ok(p);
    gst_promise_unref(p);
    gst_webrtc_session_description_free(description);
    return ok;
}

static gboolean gather(gpointer unused)
{
    (void)unused;
    GstWebRTCICEGatheringState state;
    g_object_get(rtc,"ice-gathering-state",&state,NULL);
    if(state!=GST_WEBRTC_ICE_GATHERING_STATE_COMPLETE &&
       g_get_monotonic_time()-offer_time<2200000) return G_SOURCE_CONTINUE;
    GstWebRTCSessionDescription *local=NULL;
    g_object_get(rtc,"local-description",&local,NULL);
    if(!local){ fail("local-description"); return G_SOURCE_REMOVE; }
    gchar *sdp=gst_sdp_message_as_text(local->sdp);
    if(!sdp || !strstr(sdp,"a=candidate:")) fail("ice-candidate");
    else if(!strstr(sdp,"H264/90000") || !strstr(sdp,"a=recvonly")) fail("codec-h264");
    else {
        JsonNode *node=json_node_init_string(json_node_alloc(),sdp);
        event_value("answer","sdp",node);
        json_node_unref(node);
    }
    g_free(sdp);
    gst_webrtc_session_description_free(local);
    return G_SOURCE_REMOVE;
}

static void negotiate(JsonObject *obj)
{
    const char *sdp=json_object_get_string_member_with_default(obj,"sdp","");
    const char *ip=json_object_get_string_member_with_default(obj,"ip","");
    int latency=json_object_get_int_member_with_default(obj,"latency",35);
    if(pipeline || strlen(sdp)>131072 || !strstr(sdp,"m=application ") ||
       !strstr(sdp,"a=candidate:")){ fail("offer"); return; }
    if(!strstr(sdp,"H264/90000")){ fail("codec-h264"); return; }
    if(decoder_init(&decoder)){ fail("mpp-init"); return; }
    output_thread=g_thread_new("mpp-out",output_worker,NULL);
    if(start_pipeline(ip,latency)){ fail("pipeline"); return; }
    /* The legacy host may offer system audio. Predeclare an inactive audio
     * transceiver: webrtcbin can choose the direction before notifying the
     * application about a newly created answer transceiver. */
    if(strstr(sdp,"\nm=audio ")){
        GstCaps *caps=gst_caps_from_string("application/x-rtp,media=audio,encoding-name=OPUS");
        GstWebRTCRTPTransceiver *tr=NULL;
        g_signal_emit_by_name(rtc,"add-transceiver",
            GST_WEBRTC_RTP_TRANSCEIVER_DIRECTION_INACTIVE,caps,&tr);
        gst_caps_unref(caps);
        if(!tr){ fail("audio"); return; }
        gst_object_unref(tr);
    }
    GstSDPMessage *msg=NULL;
    if(gst_sdp_message_new_from_text(sdp,&msg)!=GST_SDP_OK){ fail("sdp"); return; }
    if(!set_description("set-remote-description",
                        gst_webrtc_session_description_new(GST_WEBRTC_SDP_TYPE_OFFER,msg))){
        fail("remote-description"); return;
    }
    GstWebRTCSessionDescription *answer=NULL;
    GstPromise *p=gst_promise_new();
    g_signal_emit_by_name(rtc,"create-answer",NULL,p);
    if(promise_ok(p) && gst_promise_get_reply(p))
        gst_structure_get(gst_promise_get_reply(p),"answer",
                          GST_TYPE_WEBRTC_SESSION_DESCRIPTION,&answer,NULL);
    gst_promise_unref(p);
    if(!answer || !set_description("set-local-description",answer)){
        fail("answer"); return;
    }
    offer_time=g_get_monotonic_time();
    g_timeout_add(15,gather,NULL);
}

static void dispatch(const char *line)
{
    JsonNode *n=json_from_string(line,NULL);
    if(n && JSON_NODE_HOLDS_OBJECT(n)){
        JsonObject *obj=json_node_get_object(n);
        const char *op=json_object_get_string_member_with_default(obj,"op","");
        if(!strcmp(op,"offer")) negotiate(obj);
        else if(!strcmp(op,"latency") && rtc){
            gint64 ms=json_object_get_int_member_with_default(obj,"ms",42);
            if(rklink_latency_valid(ms)){
                g_object_set(rtc,"latency",(guint)ms,NULL);
                GstElement *jb=current_buffer();
                if(jb){
                    g_object_set(jb,"latency",(guint)ms,NULL);
                    gst_object_unref(jb);
                }
            }
        }
        else if(!strcmp(op,"send")) send_message(json_object_get_member(obj,"data"));
        else if(!strcmp(op,"motion")) send_motion(json_object_get_member(obj,"data"));
#ifdef RKLINK
        else if(!strcmp(op,"cursor") || !strcmp(op,"contact")){
            int touch=!strcmp(op,"contact");
            gint64 x=json_object_get_int_member_with_default(obj,"x",-1);
            gint64 y=json_object_get_int_member_with_default(obj,"y",-1);
            if(x<0 || x>=2048 || y<0 || y>=1536) x=y=-1;
            if(contact_timeout){ g_source_remove(contact_timeout); contact_timeout=0; }
            if(touch && x<0) contact_timeout=g_timeout_add(65,clear_contact,NULL);
            else point_update((int)x,(int)y,touch);
        }
        else if(!strcmp(op,"crop")){
            /* Local stdin only. Reject oversized values before narrowing. */
            gint64 id=json_object_get_int_member_with_default(obj,"id",0);
            gint64 x=json_object_get_int_member_with_default(obj,"x",-1);
            gint64 y=json_object_get_int_member_with_default(obj,"y",-1);
            gint64 w=json_object_get_int_member_with_default(obj,"w",-1);
            gint64 h=json_object_get_int_member_with_default(obj,"h",-1);
            int queued=0;
            if(shown && id>0 && id<=G_MAXINT && w>=250000 && w<=1000000 &&
               w==h && x>=0 && y>=0 && x<=1000000-w && y<=1000000-h){
                gint64 px=json_object_get_int_member_with_default(obj,"px",-1);
                gint64 py=json_object_get_int_member_with_default(obj,"py",-1);
                if(px<0 || px>=2048 || py<0 || py>=1536) px=py=-1;
                if(contact_timeout){ g_source_remove(contact_timeout); contact_timeout=0; }
                g_mutex_lock(&screen_lock);
                if(!crop.id){
                    crop=(CropCommand){(int)id,(int)x,(int)y,(int)w,(int)h};
                    cursor.x=(int)px; cursor.y=(int)py; cursor.touch=0; cursor.pending=1;
                    g_cond_signal(&wake);
                    queued=1;
                }
                g_mutex_unlock(&screen_lock);
            }
            if(!queued) printf("{\"event\":\"crop\",\"id\":%"G_GINT64_FORMAT",\"ok\":false}\n",id);
        }
        else if(!strcmp(op,"flash") && shown){
            gint64 x=json_object_get_int_member_with_default(obj,"x",-1);
            gint64 y=json_object_get_int_member_with_default(obj,"y",-1);
            gint64 w=json_object_get_int_member_with_default(obj,"w",0);
            gint64 h=json_object_get_int_member_with_default(obj,"h",0);
            if(x>=0 && x<2048 && y>=1536-RKLINK_BAR_MAX && y<1536 && w>0 && w<=2048-x && h>0 && h<=1536-y){
                if(flash_timeout) g_source_remove(flash_timeout);
                g_mutex_lock(&screen_lock);
                highlight=(Highlight){1,(int)x,(int)y,(int)w,(int)h};
                g_cond_signal(&wake);
                g_mutex_unlock(&screen_lock);
                flash_timeout=g_timeout_add(105,clear_highlight,NULL);
            }
        }
        else if(!strcmp(op,"bar")){
            gint64 fd=json_object_get_int_member_with_default(obj,"fd",-1);
            gint64 h=json_object_get_int_member_with_default(obj,"height",-1);
            gint64 patch=json_object_get_int_member_with_default(obj,"patch",0);
            if(h<0 || h>RKLINK_BAR_MAX || patch<0 || patch>h || (h>0 && (fd<=2 || fd>G_MAXINT))){
                puts("{\"event\":\"bar\",\"ok\":false}");
            }else{
                g_mutex_lock(&screen_lock);
                bar.fd=h?(int)fd:-1; bar.height=(int)h; bar.patch=(int)patch; bar.pending=1;
                g_cond_signal(&wake);
                g_mutex_unlock(&screen_lock);
            }
        }
#endif
        else if(!strcmp(op,"show") && decoded && !atomic_exchange(&showing,1)){
            int b=json_object_get_int_member_with_default(obj,"brightness",100);
            brightness=CLAMP(b,20,100);
            screen_thread=g_thread_new("kms-out",screen_worker,NULL);
        }else if(!strcmp(op,"quit")) g_main_loop_quit(loop);
    }else fail("command");
    if(n) json_node_unref(n);
}

static gboolean read_commands(gint fd,GIOCondition condition,gpointer unused)
{
    (void)condition; (void)unused;
    char buf[8192];
    ssize_t n=read(fd,buf,sizeof(buf));
    if(n<0 && (errno==EINTR || errno==EAGAIN)) return G_SOURCE_CONTINUE;
    if(n<=0) return stop(NULL);
    for(ssize_t i=0;i<n;i++){
        if(buf[i]=='\n'){
            if(input->len) dispatch(input->str);
            g_string_truncate(input,0);
        }else if(input->len<262144) g_string_append_c(input,buf[i]);
        else { fail("command-size"); return G_SOURCE_REMOVE; }
    }
    return G_SOURCE_CONTINUE;
}

static gboolean report(gpointer unused)
{
    (void)unused;
    if(!rtc) return G_SOURCE_CONTINUE;
    static unsigned last_in,last_out,stalled;
    unsigned in=submitted,out=decoded;
    if(in!=last_in && out==last_out){
        if(++stalled>=5) fail("mpp-stalled");
    }else stalled=0;
    last_in=in; last_out=out;
    GstWebRTCPeerConnectionState state;
    g_object_get(rtc,"connection-state",&state,NULL);
    if(state==GST_WEBRTC_PEER_CONNECTION_STATE_FAILED ||
       state==GST_WEBRTC_PEER_CONNECTION_STATE_CLOSED) fail("connection");
    GstStructure *stats=NULL;
    GstElement *jb=current_buffer();
    guint latency=0;
    if(jb){
        g_object_get(jb,"stats",&stats,"latency",&latency,NULL);
        gst_object_unref(jb);
    }
    guint64 lost=0,late=0,fixed=0,packets=0,jitter_ns=0;
    gint64 jitter_us=-1;
    if(stats){
        gst_structure_get_uint64(stats,"num-pushed",&packets);
        if(gst_structure_get_uint64(stats,"avg-jitter",&jitter_ns) && jitter_ns!=G_MAXUINT64)
            jitter_us=(gint64)(jitter_ns/1000);
        gst_structure_get_uint64(stats,"num-lost",&lost);
        gst_structure_get_uint64(stats,"num-late",&late);
        gst_structure_get_uint64(stats,"rtx-success-count",&fixed);
        gst_structure_free(stats);
    }
    printf("{\"event\":\"stats\",\"submitted\":%u,\"decoded\":%u,\"shown\":%u,"
           "\"dropped\":%u,\"decode_us\":%ld,\"present_us\":%ld,\"refreshes\":%u,"
           "\"jitter_us\":%"G_GINT64_FORMAT",\"packets\":%"G_GUINT64_FORMAT",\"latency_ms\":%d,"
           "\"lost\":%"G_GUINT64_FORMAT",\"late\":%"G_GUINT64_FORMAT",\"repaired\":%"G_GUINT64_FORMAT"}\n",
           submitted,decoded,shown,dropped,decode_us,present_us,refreshes,jitter_us,packets,
           latency ? (int)latency:-1,lost,late,fixed);
    return G_SOURCE_CONTINUE;
}

int main(void)
{
    signal(SIGPIPE,SIG_IGN);
    setvbuf(stdout,NULL,_IOLBF,0);
    gst_init(NULL,NULL);
    latest=av_frame_alloc();
    if(!latest) return 1;
    loop=g_main_loop_new(NULL,FALSE);
    input=g_string_new(NULL);
    g_unix_signal_add(SIGTERM,stop,NULL);
    g_unix_signal_add(SIGINT,stop,NULL);
    g_unix_fd_add(STDIN_FILENO,G_IO_IN|G_IO_HUP|G_IO_ERR,read_commands,NULL);
    g_timeout_add(1000,report,NULL);
    g_main_loop_run(loop);
    stopping=1;
    g_mutex_lock(&screen_lock);
    g_cond_signal(&wake);
    g_cond_signal(&first_input);
    g_mutex_unlock(&screen_lock);
    if(screen_thread) g_thread_join(screen_thread);
    if(pipeline) gst_element_set_state(pipeline,GST_STATE_NULL);
    if(output_thread) g_thread_join(output_thread);
    av_frame_free(&latest);
    decoder_destroy(&decoder);
    g_clear_object(&channel);
    g_clear_object(&motion);
    gst_clear_object(&depay);
    gst_clear_object(&rtc);
    gst_clear_object(&pipeline);
    gst_clear_object(&jitter);
    g_string_free(input,TRUE);
    g_main_loop_unref(loop);
    return failed ? 1 : 0;
}

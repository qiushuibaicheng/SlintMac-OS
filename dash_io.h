/* Session-only replay of the first bytes of recently shown DASH tracks.
 * No cookie access. The whole signed track URL must match. Never write files.
 * Each track has a single producer. Once published, bytes stay immutable. */
#include <libavformat/avio.h>
#include <libavutil/mem.h>
enum { TRACKS=16, DASH_BUFFER=32768 };
typedef struct {
    char *url;
    unsigned char *bytes;
    int cap,refs;
    int64_t size,stamp;
    _Atomic int filled;
} Prefix;
static Prefix prefixes[TRACKS];
static pthread_mutex_t prefix_lock=PTHREAD_MUTEX_INITIALIZER;

typedef struct {
    Prefix *prefix;
    AVIOContext *wire,*proxy;
    AVIOInterruptCB interrupt;
    AVDictionary *opts;
    int64_t pos;
    int writing,hit,started,connected;
    pthread_t opener;
} DashIO;

static Prefix *prefix_get(const char *url,int audio,int *writer)
{
    int64_t stamp=US();
    Prefix *found=NULL,*slot=NULL;
    pthread_mutex_lock(&prefix_lock);
    for(int i=0;i<TRACKS;i++){
        Prefix *b=prefixes+i;
        if(b->url && stamp-b->stamp<180000000 && !strcmp(b->url,url) &&
           atomic_load(&b->filled)>0){
            found=b;
            break;
        }
        if(!b->refs && (!slot || b->stamp<slot->stamp))slot=b;
    }
    if(!found && slot){
        free(slot->url); free(slot->bytes);
        memset(slot,0,sizeof(*slot));
        slot->cap=audio?128*1024:2*1024*1024;
        slot->url=strdup(url);
        slot->bytes=malloc(slot->cap);
        if(slot->url && slot->bytes){
            slot->stamp=stamp;slot->size=-1;
            *writer=1;found=slot;
        }else{
            free(slot->url);free(slot->bytes);slot->url=NULL;slot->bytes=NULL;
        }
    }
    if(found)found->refs++;
    pthread_mutex_unlock(&prefix_lock);
    return found;
}

static void *dash_connect(void *opaque)
{
    DashIO *d=opaque;
    d->connected=avio_open2(&d->wire,d->prefix->url,AVIO_FLAG_READ,&d->interrupt,&d->opts);
    av_dict_free(&d->opts);
    return NULL;
}
static int dash_join(DashIO *d)
{
    if(d->started){
        pthread_join(d->opener,NULL);
        d->started=0;
    }
    return d->wire && d->connected>=0 ? 0 : AVERROR(EIO);
}
static int d_read(void *opaque,uint8_t *buf,int count)
{
    DashIO *d=opaque;
    Prefix *b=d->prefix;
    if(d->interrupt.callback(d->interrupt.opaque))return AVERROR_EXIT;
    int cached=atomic_load(&b->filled);
    if(d->pos<cached){
        int n=FFMIN(count,cached-(int)d->pos);
        memcpy(buf,b->bytes+d->pos,n);
        d->pos+=n;
        return n;
    }
    if(b->size>0 && d->pos>=b->size)return AVERROR_EOF;
    if(dash_join(d)<0)return AVERROR(EIO);
    if(avio_tell(d->wire)!=d->pos && avio_seek(d->wire,d->pos,SEEK_SET)!=d->pos)
        return AVERROR(EIO);
    int n=avio_read_partial(d->wire,buf,count);
    /* A short response can also end exactly on a packet boundary. */
    if((n==0 || n==AVERROR_EOF) && b->size>d->pos)return AVERROR(EIO);
    if(n<=0)return n?n:AVERROR_EOF;
    if(d->writing && d->pos==cached && cached<b->cap){
        int add=FFMIN(b->cap-cached,n);
        memcpy(b->bytes+cached,buf,add);
        atomic_store(&b->filled,cached+add);
    }
    d->pos+=n;
    return n;
}
static int64_t d_seek(void *opaque,int64_t off,int whence)
{
    DashIO *d=opaque;
    whence &= ~AVSEEK_FORCE;
    if(whence==AVSEEK_SIZE)return d->prefix->size;
    int64_t base=whence==SEEK_SET?0:whence==SEEK_CUR?d->pos:whence==SEEK_END?d->prefix->size:-1;
    if(base<0 || off>INT64_MAX-base || off < -base)return AVERROR(EINVAL);
    return d->pos=base+off;
}
static int dash_io(DashIO *d,AVFormatContext *fmt,const char *url,int audio,AVDictionary *opt)
{
    Prefix *b=prefix_get(url,audio,&d->writing);
    if(!b)return -1;
    d->prefix=b;
    d->interrupt=fmt->interrupt_callback;
    /* A preloaded HTTP response can go stale while its queue is full.
     * Let libavformat resume seekable responses at the exact wire offset,
     * before MOV sees a short sample. No restart at zero or retry at EOF.
     * Two 3s reads stay inside the player's 7s no-progress watchdog. */
    if(av_dict_copy(&d->opts,opt,0)<0 ||
       av_dict_set(&d->opts,"reconnect","1",0)<0 ||
       av_dict_set(&d->opts,"reconnect_max_retries","1",0)<0 ||
       av_dict_set(&d->opts,"reconnect_delay_max","0",0)<0 ||
       av_dict_set(&d->opts,"rw_timeout","3000000",0)<0)return -1;
    if(d->writing){
        dash_connect(d);
        if(dash_join(d)<0)return -1;
        b->size=avio_size(d->wire);
    }else{
        d->hit=1;
        if(atomic_load(&b->filled)==b->size){
            av_dict_free(&d->opts); // The entire short track is in memory.
        }else if(!pthread_create(&d->opener,NULL,dash_connect,d)){
            d->started=1;
        }else dash_connect(d);
    }
    uint8_t *bytes=av_malloc(DASH_BUFFER);
    if(!bytes)return -1;
    d->proxy=avio_alloc_context(bytes,DASH_BUFFER,0,d,d_read,NULL,d_seek);
    if(!d->proxy){av_free(bytes);return -1;}
    d->proxy->seekable=b->size>0?AVIO_SEEKABLE_NORMAL:0;
    fmt->flags|=AVFMT_FLAG_CUSTOM_IO;
    fmt->pb=d->proxy;
    return 0;
}
static void dash_close(DashIO *d)
{
    if(!d->prefix)return;
    dash_join(d);
    av_dict_free(&d->opts);
    avio_closep(&d->wire);
    if(d->proxy){
        av_freep(&d->proxy->buffer);
        avio_context_free(&d->proxy);
    }
    pthread_mutex_lock(&prefix_lock);
    d->prefix->refs--;
    pthread_mutex_unlock(&prefix_lock);
}

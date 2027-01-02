/* The renderer accepts only sealed, fixed-format pixels. Neither text,
 * artwork codecs, access handles nor paths enter the display process. */
enum { WORD_W=736, WORD_H=128, WORD_SIZE=WORD_W*WORD_H, ROW_STEP=166, SMALL_H=105, SMALL_W=WORD_W*SMALL_H/WORD_H };
static struct {
    uint8_t masks[6*WORD_SIZE], bars[93];
    // Cache the four small neighbouring rows. At most two glyph runs
    // change scale while all five rows glide to their new positions.
    uint8_t small[6][SMALL_H*SMALL_W], scaled[6], refresh[2];
    int moving,words,settled[2],clear[2],level,peak;
    double stamp,angle,scroll,beat;
    uint32_t accent;
} playing;

static const unsigned char *texture_map(int fd,size_t len){
    struct stat st;
    if(fd<0 || fstat(fd,&st) || !S_ISREG(st.st_mode) || st.st_size!=(off_t)len)return NULL;
    int seals=fcntl(fd,F_GET_SEALS),required=F_SEAL_SHRINK|F_SEAL_GROW|F_SEAL_WRITE|F_SEAL_SEAL;
    if(seals<0 || (seals&required)!=required || fstat(fd,&st) || st.st_size!=(off_t)len)return NULL;
    void *ptr=mmap(NULL,len,PROT_READ,MAP_PRIVATE,fd,0);
    return ptr==MAP_FAILED?NULL:ptr;
}
static uint32_t music_color(uint32_t tint,int ink,int level){
    unsigned a=((255-level)*ink+127)/255;
    return ((a+level)<<24) | ((((tint>>16)&255)*a/255)<<16) |
        ((((tint>>8)&255)*a/255)<<8) | ((tint&255)*a/255);
}
#include "rklyrics.h"
#include "rkmovie.h"
#ifdef SLINT_GPU_DISC
#include "rkdisc_async.h"
#endif
static void record_frame(Surface *s,int first,double angle,int mv,int side,double stamp,int moving,int level){
#ifdef SLINT_GPU_DISC
    int hit=disc_try(s,first,angle,moving,level);
#ifdef DISC_CHECK
    if(hit)disc.hits++;else disc.misses++;
#endif
    if(hit){
        if(mv)mv_draw(s,side,stamp,level);
        return;
    }
#else
    (void)moving;(void)level;
#endif
    rec_draw(s,first,angle,mv,side,stamp);
}
static void words_draw(Surface *s,int side,int first,double stamp,int level){
    if(!playing.words && !playing.clear[side])return;
    if(!first && playing.settled[side])return;
    float t=playing.scroll>0?fminf(1.f,(float)((stamp-playing.scroll)/.39)):1.f;
    float remain=(1.f-t)*(1.f-t)*(1.f-t);
    int offset=(int)lroundf(remain*ROW_STEP);
    uint32_t dim=(uint32_t)level<<24;
    // Each row has a fixed hit target. During a step the outgoing first row
    // and incoming last row are both clipped to the five-line viewport.
    #pragma omp parallel for schedule(static,1) num_threads(3)
    for(int k=-1;k<5;k++){
        int center=339+ROW_STEP*k+offset;
        if(center+ROW_STEP/2<=256 || center-ROW_STEP/2>=1086)continue;
        float d=fabsf(k-2+remain);
        float weight=fmaxf(0.f,1.f-d);
        float opacity=d<1?1.f-.36f*d:d<2?.64f-.26f*(d-1):.38f*(3-d);
        int height=(int)lroundf(WORD_H*(.82f+.18f*weight));
        int width=(WORD_W*height)/WORD_H;
        uint32_t ink[256];
        unsigned color=(int)(weight*117),tint=0;
        for(int c=0;c<24;c+=8){
            unsigned accent=(playing.accent>>c)&255;
            tint|=(255-(255-accent)*color/255)<<c;
        }
        for(int i=0;i<256;i++)ink[i]=music_color(tint,(int)(opacity*i+.5f),level);
        const unsigned char *mask=playing.masks+(k+1)*WORD_SIZE;
        // Smooth subtle size changes without re-shaping any glyphs. The
        // centre row is pixel exact at rest. Keep the edge taps in bounds.
        uint8_t *cache=playing.small[k+1];
        int small=height==SMALL_H, reuse=small && playing.scaled[k+1];
        int source_x[WORD_W];
        if(!reuse && width!=WORD_W)for(int x=0;x<width;x++){
            source_x[x]=((2*x+1)*128*WORD_W)/width-128;
        }
        for(int y=center-83;y<center+83;y++){
            if(y<256||y>=1086)continue;
            uint32_t *dst=(uint32_t *)(s->map+(size_t)y*s->pitch)+SONG_X;
            int dy=y-center+height/2;
            int x=0;
            if(playing.words && dy>=0 && dy<height){
                if(reuse){
                    const unsigned char *line=cache+dy*SMALL_W;
                    for(;x<width;x++)dst[x]=ink[line[x]];
                }else if(width==WORD_W){
                    const unsigned char *line=mask+dy*WORD_W;
                    for(;x<width;x++)dst[x]=ink[line[x]];
                }else{
                    int sy=((2*dy+1)*128*WORD_H)/height-128,fy=sy&255;
                    const unsigned char *line=mask+(sy>>8)*WORD_W;
                    uint8_t mix[WORD_W];
                    for(int i=0;i<WORD_W;i++)
                        mix[i]=(line[i]*(256-fy)+line[i+WORD_W]*fy+128)>>8;
                    for(;x<width;x++){
                        int sx=source_x[x],u=sx>>8,w=sx&255;
                        unsigned v=(mix[u]*(256-w)+mix[u+1]*w+128)>>8;
                        if(small)cache[dy*SMALL_W+x]=v;
                        dst[x]=ink[v];
                    }
                }
            }
            for(;x<WORD_W;x++)dst[x]=dim;
        }
        if(playing.words && small && center>=339 && center<=1003)playing.scaled[k+1]=1;
    }
    playing.settled[side]=t>=1.f;
    playing.clear[side]=playing.words;
}
static void beat_draw(Surface *s,int side,double stamp,int level){
    if(stamp-playing.beat>=.047){
        if(playing.peak!=playing.bars[92] || memcmp(playing.bars,playing.bars+1,92)){
            memmove(playing.bars,playing.bars+1,92);
            playing.bars[92]=playing.peak;
            playing.refresh[0]=playing.refresh[1]=1;
        }
        playing.beat=stamp;
    }
    if(fx.drawn[side] && !playing.refresh[side])return;
    playing.refresh[side]=0;
    uint32_t row[930];
    for(int y=0;y<64;y++){
        int d=abs(y-32);
        for(int i=0;i<93;i++){
            int h=2+(playing.bars[i]*28)/255;
            int a=185-(93-i);
            uint32_t c=music_color(playing.accent,d<h?a:d==h?a/2:0,level);
            for(int j=0;j<10;j++)row[i*10+j]=j<5?c:(uint32_t)level<<24;
        }
        memcpy(s->map+(size_t)(REC_BEAT_Y+y)*s->pitch+154*4,row,sizeof row);
    }
}
static int music_packet(Motion m,int fd){
    if(m.op==F_RECORD){
        size_t bytes=768*768*3;
        const unsigned char *rgb=texture_map(fd,bytes);
        if(!rgb || !record_ready || fx.disabled){
            if(rgb)munmap((void *)rgb,bytes);
            record_ready=0;
            printf("music-off\n");fflush(stdout);
            return 0;
        }
        if(ffinish(1)){munmap((void *)rgb,bytes);return -1;}
        fx.kind=F_RECORD;fx.token=m.token;fx.begun=now();
#ifndef TV_WALL
        fx.wall_start=background_updates();
        fx.staged=fx.primed=fx.saved=fx.hold=fx.dirty=fx.fast=fx.intro=0;
        fx.feedback=0;
#endif
        fx.drawn[0]=fx.drawn[1]=fx.late=fx.max_gap=fx.frames=0;
        fx.seq=0;
        playing.accent=(m.src.x&0xffffff)?(m.src.x&0xffffff):0xfffaff;
        solo.dim=-1;lyrics_cues(NULL);movie.on=0;
        rec_prepare(rgb);
#ifdef SLINT_GPU_DISC
        disc_begin(fd);
#endif
        munmap((void *)rgb,bytes);
        playing.stamp=now();
    }
    if(fx.kind!=F_RECORD||m.token!=fx.token)return 0;
    if(m.op==F_FINISH)return ffinish(0);
    if(m.op==F_RECORD||m.op==F_PULSE){
        int moving=m.flags&1;
        if(!moving && m.src.y!=(int)solo.at)fx.dirty=1;
        song_clock(m.src.y,now(),playing.moving,!moving || moving!=playing.moving || m.op==F_RECORD);
        if(moving!=playing.moving || m.op==F_RECORD){
            fx.dirty=1;playing.stamp=now();fx.seq=0;
        }
        playing.moving=moving;playing.peak=m.dock&255;
        fx.deadline=now()+2.4;
    }else if(m.op==F_WORDS||m.op==F_CLEAR){
        if(m.op==F_WORDS){
            size_t length=5*WORD_SIZE+sizeof(solo.cue);
            const unsigned char *mask=texture_map(fd,length);
            if(!mask){
                length=5*WORD_SIZE;
                mask=texture_map(fd,length);
                if(!mask)return 0;
            }
            lyrics_cues(length>5*WORD_SIZE?mask+5*WORD_SIZE:NULL);
            song_clock(m.src.y,now(),playing.moving,0);
            if(playing.words && (m.flags&1)){
                memcpy(playing.masks,playing.masks+WORD_SIZE,WORD_SIZE);
                playing.scroll=now();
            }else playing.scroll=0;
            memcpy(playing.masks+WORD_SIZE,mask,5*WORD_SIZE);
            munmap((void *)mask,length);
            playing.words=1;
            mv_plan((m.flags&2)?m.dock:-1);
        }else{
            lyrics_cues(NULL);movie.on=0;playing.words=0;playing.scroll=0;
            memset(playing.masks,0,sizeof playing.masks);
        }
        memset(playing.scaled,0,sizeof playing.scaled);
        playing.settled[0]=playing.settled[1]=0;
        fx.dirty=1;
    }
    return 0;
}
static int music_tick(void){
    double stamp=now();
    int active=playing.moving || (playing.words && (!playing.settled[0] || !playing.settled[1]));
    fx.painted=active;
    if(!active && !fx.dirty)return 0;
    fx.dirty=0;
    int side=fx.side;
    if(playing.moving){
        playing.angle=fmod(playing.angle+(stamp-playing.stamp)*.349065850398866,6.283185307179586);
    }
    playing.stamp=stamp;
    int level=(100-shown_light)*65535*78/10000>>8;
    if(level!=playing.level){fx.drawn[0]=fx.drawn[1]=0;playing.level=level;}
    Surface *s=&fx.buf[side];
    record_frame(s,!fx.drawn[side],playing.angle,movie.on,side,stamp,playing.moving,level);
    if(!movie.on){
        words_draw(s,side,!fx.drawn[side],stamp,level);
        lyrics_draw(s,side,stamp,level);
    }
    beat_draw(s,side,stamp,level);
    fx.drawn[side]=1;
    if(fpresent()){
        record_ready=0;
        printf("music-off\n");fflush(stdout);
        return ffinish(2);
    }
    return 0;
}

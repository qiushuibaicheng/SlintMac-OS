/* Small guest on the active lyric. See THIRD_PARTY.md for animation credits.
 * Prepacked BGRA cells are the only new input. No video or audio decoder. */
enum { HOPS=64, PET_EDGE=80, PET_COUNT=24, PET_FRAMES=8,
       PET_PATCH=108, SONG_Y=607 };
#ifdef TV_WALL
enum { SONG_X=1416 };
#else
enum { SONG_X=1188 };
#endif
typedef struct {uint32_t begin,end; uint16_t x0,x1,y0,y1;} Syllable;
_Static_assert(sizeof(Syllable)==16,"lyric packet layout");
static struct {
    Syllable cue[HOPS];
    int count,painted[2],left[2],top[2],seed;
    uint32_t sung[256],lit[256],waiting[256];
    int dim;
    double at,when;
} solo;

static uint32_t whale[PET_COUNT][PET_FRAMES][PET_EDGE*PET_EDGE];
static int pet_ready;
extern size_t ZSTD_decompress(void *,size_t,const void *,size_t);
static void pet_load(void){
    // One read before wallpaper playback; the UI never touches the bank.
    int fd=open("lyric-pet.zst",O_RDONLY|O_NOFOLLOW|O_NONBLOCK|O_CLOEXEC);
    if(fd<0)return;
    struct stat st;
    if(!fstat(fd,&st)&&S_ISREG(st.st_mode)&&!st.st_uid&&!(st.st_mode&022)
            && st.st_size>0 && st.st_size<(off_t)sizeof whale){
        size_t n=(size_t)st.st_size;
        void *src=malloc(n);
        if(src && pread(fd,src,n,0)==(ssize_t)n)
            pet_ready=ZSTD_decompress(whale,sizeof whale,src,n)==sizeof whale;
        free(src);
    }
    close(fd);
}
static inline unsigned pet_mix(unsigned a,unsigned b,int w){
    unsigned rb=(((a&0xff00ff)*(256-w)+(b&0xff00ff)*w)>>8)&0xff00ff;
    unsigned ag=((((a>>8)&0xff00ff)*(256-w)+((b>>8)&0xff00ff)*w)&0xff00ff00);
    return ag|rb;
}
static inline unsigned pet_pixel(const uint32_t *p,int x,int y){
    const uint32_t *q=p+(y>>8)*PET_EDGE+(x>>8);
    return pet_mix(pet_mix(q[0],q[1],x&255),pet_mix(q[PET_EDGE],q[PET_EDGE+1],x&255),y&255);
}
static void lyrics_cues(const unsigned char *data){
    solo.seed=data?(solo.seed+solo.count)%PET_COUNT:0;
    solo.count=0;
    solo.painted[0]=solo.painted[1]=0;
    if(!data)return;
    uint32_t previous=0;
    for(int i=0;i<HOPS;i++){
        Syllable p;
        memcpy(&p,data+sizeof(p)*i,sizeof p);
        if(!p.end)break;
        if(p.begin<previous || p.end<=p.begin || p.end>86460000 ||
           p.x0>=p.x1 || p.x1>WORD_W || p.y0>=p.y1 || p.y1>WORD_H){solo.count=0;return;}
        solo.cue[solo.count++]=p;
        previous=p.end;
    }
}
static void song_clock(int ms,double stamp,int advance,int reset){
    if(ms<0 || ms>86400000)return;
    double prior=solo.at+(advance?(stamp-solo.when)*1000.:0.);
    // Filter a little jitter in mpv samples. A seek always snaps immediately.
    double diff=ms-prior;
    solo.at=reset || fabs(diff)>130 ? ms : prior+diff*.16;
    solo.when=stamp;
}
static inline float cap01(float x){return fminf(1.f,fmaxf(0.f,x));}
static inline float ease01(float x){x=cap01(x);return x*x*(3.f-2.f*x);}
static void lyrics_palette(int level){
    if(solo.dim==level)return;
    solo.dim=level;
    unsigned color=0;
    for(int c=0;c<24;c+=8)
        color|=(144+111*((playing.accent>>c)&255)/255)<<c;
    for(int n=0;n<256;n++){
        solo.sung[n]=music_color(color,n,level);
        solo.lit[n]=music_color(0xffffff,n,level);
        solo.waiting[n]=music_color(0xfffcff,n*174/255,level);
    }
}
static void starlight(Surface *s,int cx,int cy,int r,int alpha,int level){
    for(int y=-r;y<=r;y++){
        int radius=(r-abs(y))*(r-abs(y))/(r+1);
        uint32_t *p=(uint32_t *)(s->map+(size_t)(cy+y)*s->pitch)+cx;
        for(int x=-radius;x<=radius;x++)
            p[x]=music_color(0xfff5c6,alpha*(r+1-abs(x)-abs(y))/(r+1),level);
    }
}
static void pet_draw_at(Surface *s,int i,float phase,double ms,const Syllable *cur,
        int same,float start,float lift,float edge,float w,float h,float center,float y,
        float fade,int level,int left){
    int top=(int)floorf(y),bottom=(int)ceilf(y+h);
    int pose=(solo.seed+i)%PET_COUNT;
    float motion=ease01(fminf(phase*1.45f,(float)(ms-cur->begin)/540.f));
    float frame=motion*(PET_FRAMES-1);
    int f=(int)frame;
    const uint32_t *a=whale[pose][f], *b=whale[pose][f<7?f+1:f];
    int mix=(int)((frame-f)*256);
    if(same && start>.63f){
        a=whale[pose][7];b=whale[(pose+1)%PET_COUNT][0];
        mix=(int)(ease01((start-.63f)/.37f)*256);
    }
    int strength=(int)((255-level)*fade+.5f);
    float step=PET_EDGE*256.f/w;
    // Use fractional pixel coordinates even for very short (Latin) runs.
    for(int row=top;row<bottom;row++){
        float v=(row+.5f-y)/h;
        int sy=(int)((v*PET_EDGE-.5f)*256);
        if(sy<0||sy>=(PET_EDGE-1)*256)continue;
        float start_x=center-.5f*w+(.52f-v)*lift*edge*.079f;
        int begin=(int)floorf(start_x),end=(int)ceilf(start_x+w);
        if(begin<SONG_X)begin=SONG_X;
        if(end>SONG_X+WORD_W)end=SONG_X+WORD_W;
        uint32_t *dst=(uint32_t *)(s->map+(size_t)row*s->pitch);
        for(int col=begin;col<end;col++){
            int sx=(int)((col+.5f-start_x)*step-128.f);
            if(sx<0||sx>=(PET_EDGE-1)*256)continue;
            unsigned c=pet_mix(pet_pixel(a,sx,sy),pet_pixel(b,sx,sy),mix);
            if(c)dst[col]=pet_mix(0,c,strength)+((uint32_t)level<<24);
        }
    }
    int mid=(int)lroundf(center);
    int shine=(int)(230*fade);
    if(mid-47>=left)starlight(s,mid-41,top+(int)(h*.62f),4+(int)(lift*2),shine*2/3,level);
    if(mid+48<left+PET_PATCH)starlight(s,mid+41,top+(int)(h*.38f),6-(int)(lift*3),shine,level);
}
// At rest, repaint just the active run and a tiny patch around the character.
// Adjacent masks end at y=557 and start at y=785, even on wrapped lines.
static void lyrics_draw(Surface *s,int side,double stamp,int level){
    if(!playing.words || !solo.count)return;
    int settled=playing.settled[side];
    float scroll=playing.scroll>0 ? cap01((float)(stamp-playing.scroll)/.39f) : 1.f;
    float remain=(1-scroll)*(1-scroll)*(1-scroll);
    if(!settled)solo.painted[side]=0; // gliding rows already repainted the viewport
    double ms=solo.at+(playing.moving?(stamp-solo.when)*1000.:0.);
    int i=0;
    while(i+1<solo.count && ms>=solo.cue[i+1].begin)i++;
    const Syllable *cur=solo.cue+i, *next=i+1<solo.count?cur+1:NULL;
    const Syllable *last=solo.cue+solo.count-1;
    float dur=(float)(cur->end-cur->begin);
    float phase=cap01((float)(ms-cur->begin)/dur);
    int active=ms>=cur->begin && ms<cur->end;
    int split=ms<cur->begin ? 0 : active ? cur->x0 : cur->x1;
    int limit=active?cur->x1:split;
    uint32_t dim=(uint32_t)level<<24;
    if(solo.painted[side]){
        int l=solo.left[side],t=solo.top[side];
        for(int y=t;y<t+solo.painted[side];y++){
            uint32_t *dst=(uint32_t *)(s->map+(size_t)y*s->pitch)+l;
            for(int x=0;x<PET_PATCH;x++)dst[x]=dim;
        }
        solo.painted[side]=0;
    }
    lyrics_palette(level);
    const unsigned char *mask=playing.masks+3*WORD_SIZE;
    if(settled)for(int y=0;y<WORD_H;y++){
        uint32_t *dst=(uint32_t *)(s->map+(size_t)(SONG_Y+y)*s->pitch)+SONG_X;
        const unsigned char *a=mask+y*WORD_W;
        int left=y<cur->y0?WORD_W:y>=cur->y1?0:split;
        int right=y<cur->y0?WORD_W:y>=cur->y1?0:limit;
        int x=0;
        for(;x<left;x++)dst[x]=solo.sung[a[x]];
        for(;x<right;x++)dst[x]=solo.lit[a[x]];
        for(;x<WORD_W;x++)dst[x]=solo.waiting[a[x]];
    }
    if(ms<solo.cue[0].begin-200. || ms>last->end+350)return;
    // Keep long notes planted. Hop late in each syllable with a shallow arc.
    float flight=fminf(235.f,dur*.78f);
    float start=cap01(1.f+(float)(ms-cur->end)/flight);
    int same=next && next->y0==cur->y0 && next->begin-cur->end<180;
    float lift=same?4*start*(1-start):0;
    float x=.5f*(cur->x0+cur->x1);
    if(same)x+=ease01(start)*(.5f*(next->x0+next->x1)-x);
    float fade=ease01((float)(ms-solo.cue[0].begin+200)/180)*
               ease01((float)(last->end+350-ms)/300);
    if(next && !same)fade*=ease01((float)(cur->end-ms)/140);
    if(i && (cur[-1].y0!=cur->y0 || cur->begin-cur[-1].end>=180))
        fade*=ease01((float)(ms-cur->begin)/125);
    if(playing.scroll>0.)fade*=ease01((scroll-.18f)*3.3f);
    if(fade<.01f)return;
    // Complete the next pose *at* landing, blending during the last part
    // of the jump. For long syllables, settle into the pose before takeoff.
    if(!pet_ready)return;
    int below=cur->y0>=58 && cur->y1>86;
    float room=below?785-(SONG_Y+cur->y1):SONG_Y+cur->y0-558;
    // Extend into the interline gap, always outside both rows' ink.
    float edge=fminf(80.f,room-6.f);
    if(edge<32)return;
    float rebound=expf(-phase*10.f)*sinf(phase*18.f);
    float breath=sinf((float)fmod(ms,1390.)*.00452f);
    float squash=.082f*rebound-.025f*lift;
    float h=edge*(1.f-squash),w=edge*(1.f+.5f*squash);
    float arc=fminf(10.f,edge*.12f)*lift;
    float dy=arc+.95f*breath+.8f*rebound;
    float y=below?SONG_Y+cur->y1+2+dy:SONG_Y+cur->y0-2-dy-h;
    y=fminf(784.f-h,fmaxf(559.f,y));
    float scale=1.f-.18f*remain;
    float center=SONG_X+fminf(WORD_W-.43f*w,fmaxf(.43f*w,x*scale));
    if(!settled)y+=ROW_STEP*remain;
    int left=(int)fminf(SONG_X+WORD_W-PET_PATCH,fmaxf(SONG_X,floorf(center-PET_PATCH*.5f)));
    int top=(int)floorf(y),bottom=(int)ceilf(y+h);
    solo.painted[side]=settled?bottom-top:0;
    solo.left[side]=left;solo.top[side]=top;
    pet_draw_at(s,i,phase,ms,cur,same,start,lift,edge,w,h,center,y,fade,level,left);
}

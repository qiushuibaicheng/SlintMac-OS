/* Lyric MV. Only validated glyph coverage and clock packets enter KMS.
 * JS authored curves and mattes are precompiled, never evaluated here. */
#include "lyric_paths.h"
enum { MV_TOP=256, MV_H=830, MV_W=WORD_W, MV_PX=MV_W*MV_H };
typedef struct { float x,y,w,h; int row; } MVBox;
typedef struct {
    unsigned tint;
    int level;
    float fade;
    uint32_t ink[256];
} MVPalette;
static struct {
    int on,id,world;
    int ready,active,brightness[2];
    float strength[2];
    uint64_t dirty[2][(MV_H+15)/16];
    // One bit per 16-pixel span containing any nonzero coverage. A fade
    // only changes those spans, plus the old foreground on this buffer.
    uint64_t coverage[9][MV_H];
    unsigned char scenes[9][MV_PX];
    const unsigned char *plate;
    MVBox glyph[HOPS];
    MVPalette palette[3][2];
} movie;
// The offscreen benchmark may also read its own private copy. Production
// always calls mv_load() with root as the only accepted owner.
static void mv_load_for_owner(uid_t owner){
    const size_t n=mv_offsets[9];
    if(movie.ready || !n || n>2000000)return;
    movie.world=-1;
    int fd=open("lyric-scenes.zst",O_RDONLY|O_NOFOLLOW|O_NONBLOCK|O_CLOEXEC);
    if(fd<0)return;
    struct stat st;
    if(!fstat(fd,&st)&&S_ISREG(st.st_mode)&&(!st.st_uid||st.st_uid==owner)&&!(st.st_mode&022)
        && st.st_size==(off_t)n){
        unsigned char *p=malloc(n);
        if(p && pread(fd,p,n,0)==(ssize_t)n){
            // No decompression, allocation or file access on the beat.
            for(int j=0;j<9;j++){
                unsigned off=mv_offsets[j],bytes=mv_offsets[j+1]-off;
                if(ZSTD_decompress(movie.scenes[j],MV_PX,p+off,bytes)!=MV_PX)
                    memset(movie.scenes[j],0,MV_PX);
                for(int y=0;y<MV_H;y++){
                    const uint8_t *row=movie.scenes[j]+y*MV_W;
                    uint64_t spans=0;
                    for(int x=0;x<MV_W;x+=16)
                        if(vmaxvq_u8(vld1q_u8(row+x)))spans|=1ULL<<(x/16);
                    movie.coverage[j][y]=spans;
                }
            }
            movie.ready=1;
        }
        free(p);
    }
    close(fd);
}
static void mv_load(void){mv_load_for_owner(0);}
static inline float mv_limit(float x,float lo,float hi){return fminf(hi,fmaxf(lo,x));}
static float mv_gap(int i){
    if(!i)return 0;
    Syllable a=solo.cue[i-1],b=solo.cue[i];
    return b.y0!=a.y0?0:mv_limit(b.x0-a.x1,0,18);
}
static int mv_break(int a,int n,int rows){
    int target=a+(n-a+rows-1)/rows;
    int best=target,span=(n-a)/rows;
    // English words and explicit CJK spaces should stay together.
    for(int k=1;k<=span/2+1;k++){
        for(int j=0;j<2;j++){
            int i=target+(j?k:-k+1);
            if(i<=a || i>n-(rows-1))continue;
            if(mv_gap(i)>3)return i;
            if(solo.cue[i].y0!=solo.cue[i-1].y0)best=i;
        }
    }
    return best;
}
static void mv_plan(int id){
    movie.on=0;
    if(id<0 || id>=36 || !solo.count)return;
    int world=id%9;
    movie.plate=movie.scenes[world];
    movie.world=world;
    movie.strength[0]=movie.strength[1]=-1;
    movie.on=1;movie.id=id;
    const struct MVShot *p=mv_shots+id;
    int n=solo.count;
    float natural=0;
    for(int i=0;i<n;i++)natural+=solo.cue[i].x1-solo.cue[i].x0+mv_gap(i);
    int rows=n<5?1:n<8 && p->rows>2?2:p->rows;
    if(natural>530 && rows<2)rows=2;
    if(natural>1010)rows=3;
    if(natural<215 && rows>1)rows=1;
    float cy=rows==3?446:rows==2?mv_limit(p->cy,395,456):p->cy;
    float spread=rows==3?208:233;
    int a=0;
    for(int row=0;row<rows;row++){
        int b=row==rows-1?n:mv_break(a,n,rows-row);
        float length=0,zmax=0,pad[HOPS],dy[HOPS];
        float center=cy+(row-(rows-1)*.5f)*spread;
        for(int i=a;i<b;i++){
            const Syllable *q=solo.cue+i;
            float t=(b-a==1?.5f:(float)(i-a)/(b-a-1));
            float u=t*16.f;
            int k=(int)fminf(u,15);
            float f=u-k;
            float y=(1-f)*p->points[k].y+f*p->points[k+1].y;
            float z=((1-f)*p->points[k].z+f*p->points[k+1].z)*.01f;
            z=mv_limit(z,.68f,1.48f);
            dy[i]=rows==1?y:mv_limit(y*(row%2?-.6f:.6f),-28,28);
            pad[i]=i==a?0:mv_gap(i)+(n>30?1.6f:4.5f);
            MVBox *g=movie.glyph+i;
            g->w=z*(q->x1-q->x0);g->h=z*(q->y1-q->y0);g->row=row;
            length+=pad[i]+g->w;
            zmax=fmaxf(zmax,fmaxf(g->w,g->h));
        }
        float maxedge=rows==1?(n<=4?159:131):rows==2?105:86;
        float scale=fminf(maxedge/zmax,(rows==1?638:575)/length);
        scale=fminf(scale,3.35f);
        float width=length*scale;
        float margin=(MV_W-width)*.5f;
        float x=margin+mv_limit((row&1?-1:1)*p->align,44-margin,margin-44);
        for(int i=a;i<b;i++){
            MVBox *g=movie.glyph+i;
            g->w*=scale;g->h*=scale;
            x+=pad[i]*scale;
            g->x=x+g->w*.5f;g->y=center+dy[i];
            x+=g->w;
        }
        a=b;
    }
}
// The camera stays inside the right pane. Clear both scanout buffers through
// words_draw when leaving MV, including a paused switch to the queue.
static inline uint32_t *mv_line(Surface *s,int y){
    return (uint32_t*)(s->map+(size_t)(y+MV_TOP)*s->pitch)+SONG_X;
}
static uint32_t mv_tint(int whitening){
    unsigned c=0;
    for(int i=0;i<24;i+=8)c|=(whitening+(255-whitening)*((playing.accent>>i)&255)/255)<<i;
    return c;
}
// Each scanout buffer retains its own last image. Track every moving element
// with a 46-bit set per tile row. Never read the uncached scanout surface.
static inline void mv_damage(int x,int y,int w,int h){
    int a=(x>0?x:0)/16;
    int b=(x+w<MV_W?x+w:MV_W);
    if(a*16>=b)return;
    uint64_t mask=((1ULL<<((b+15)/16))-1) & (~0ULL<<a);
    int limit=y+h<MV_H?y+h:MV_H;
    for(int j=(y>0?y:0)/16;j*16<limit;j++)movie.dirty[movie.active][j]|=mask;
}
static void mv_sky(Surface *s,int level,float t,float fade){
    unsigned fog[256],tint=mv_tint(36);
    int side=movie.active;
    int all=!fx.drawn[side] || level!=movie.brightness[side] || movie.strength[side]<0;
    int fading=movie.strength[side]!=fade;
    const uint64_t *coverage=movie.coverage[movie.world];
    movie.brightness[side]=level;movie.strength[side]=fade;
    for(int i=0;i<256;i++)fog[i]=music_color(tint,(int)(i*fade*.84f),level);
    const uint32x4_t blank=vdupq_n_u32(fog[0]);
    #pragma omp parallel for if(!omp_in_parallel()) num_threads(3) schedule(static)
    for(int j=0;j<(MV_H+15)/16;j++){
        uint64_t tiles=all?(1ULL<<(MV_W/16))-1:movie.dirty[side][j];
        movie.dirty[side][j]=0;
        int end=(j+1)*16<MV_H?(j+1)*16:MV_H;
        for(int y=j*16;y<end;y++){
            uint32_t *out=mv_line(s,y);
            const unsigned char *p=movie.plate+y*MV_W;
            uint64_t ink=coverage[y];
            for(uint64_t todo=tiles|(fading?ink:0);todo;todo&=todo-1){
                int x=16*__builtin_ctzll(todo);
                if(!(ink & (todo & -todo))){
                    for(int k=0;k<16;k+=4)vst1q_u32(out+x+k,blank);
                }else{
                    for(int k=x;k<x+16;k++)out[k]=fog[p[k]];
                }
            }
        }
    }
    // Moving foreground dust, meteor trails, and the light over the pier.
    const int world=movie.world;
    for(int k=0;k<39;k++){
        float phase=t*(.19f+.032f*(k%6))+k*1.74f;
        int x=55+((k*179+world*37)%619)+(int)(18*sinf(phase));
        int y=65+((k*97+world*109)%694)+(int)(30*cosf(phase));
        int a=(int)(fade*(88+76*sinf(phase*3.5f)));
        if(k%8==2){
            mv_damage(x-7,y-7,15,15);
            starlight(s,SONG_X+x,MV_TOP+y,5+(k%4),a,level);
        }else if(world==6){
            mv_damage(x-6,y-4,13,9);
            uint32_t c=music_color(0xffcbd4,a,level);
            float drift=cosf(phase);
            for(int j=-4;j<=4;j++)for(int h=-2;h<=2;h++)if(j*j+4*h*h<=17)
                mv_line(s,y+j)[x+h+(int)(j*drift)]=c;
        }else{
            mv_damage(x,y,2,2);
            uint32_t c=music_color(tint,a,level);
            mv_line(s,y)[x]=mv_line(s,y+1)[x]=c;
            if(k%3)mv_line(s,y)[x+1]=mv_line(s,y+1)[x+1]=c;
        }
    }
    if(world==0 || world==4 || world==3 || world==8){
        float q=fmodf(t*.52f+.29f,1.f);
        int x=(int)(670-530*q),y=(int)(69+161*q);
        mv_damage(x-7,y-16,60,24);
        for(int j=0;j<51;j++)
            mv_line(s,y-j*3/10)[x+j]=music_color(0xfffaff,(int)(fade*4*(51-j)*sinf(3.14159f*q)),level);
        starlight(s,SONG_X+x,MV_TOP+y,6,(int)(200*fade*sinf(3.14159f*q)),level);
    }
    if(world==5)mv_damage(557,455,33,33);
    if(world==5)starlight(s,SONG_X+573,MV_TOP+471,15,(int)(fade*(175+68*cosf(4*t))),level);
}

// Resample one shaped glyph. Clamp every tap to this advance so that an
// enlarged ideograph can never borrow ink from a neighbour or a wrapped row.
static void mv_ink(Surface *s,const MVBox *b,int i,float light,float fade,int level){
    const Syllable *q=solo.cue+i;
    const unsigned char *base=playing.masks+3*WORD_SIZE+q->y0*WORD_W+q->x0;
    int sw=q->x1-q->x0,sh=q->y1-q->y0;
    int w=(int)ceilf(b->w),h=(int)ceilf(b->h);
    if(w<1 || h<1 || w>204 || h>204 || fade<=.005f)return;
    float x0=b->x-.5f*b->w, y0=b->y-.5f*b->h;
    int left=(int)floorf(x0),top=(int)floorf(y0);
    int sx[206],next[206],mix[206];
    int edge=light>.33f?4:2;
    if(left<1||left+w+edge+2>=MV_W||top<1||top+h+edge+2>=MV_H)return;
    mv_damage(left,top,w+edge+1,h+edge+1);
    unsigned tint=mv_tint((int)(96+159*light));
    // Sung, active and waiting glyphs share these tables after entry.
    // Validate the exact inputs even when two glyphs use the same slot.
    int sharp=w>sw+12;
    MVPalette *palette=&movie.palette[light>.33f?2:light>.1f?1:0][sharp];
    uint32_t *ink=palette->ink;
    if(palette->tint!=tint || palette->level!=level || palette->fade!=fade){
        palette->tint=tint;palette->level=level;palette->fade=fade;
        for(int a=0;a<256;a++){
            int alpha=sharp?(a<32?0:a>223?255:(a-32)*255/191):a;
            ink[a]=music_color(tint,(int)(alpha*fade),level);
        }
    }
    for(int x=0;x<=w;x++){
        float u=(x+left+.5f-x0)*sw/b->w;
        int px=(int)mv_limit((u-.5f)*256,0,(sw-1)*256);
        sx[x]=px>>8;mix[x]=px&255;
        next[x]=sx[x]+1<sw?sx[x]+1:sx[x];
    }
    uint32_t shadow=music_color(0x101324,(int)(156*fade),level);
    uint32_t glint=music_color(mv_tint(0),(int)(118*fade),level);
    // Two adjacent source rows suffice for bilinear filtering. Keep the
    // full 8-bit fraction (255*256 fits in uint16_t), rounding only after
    // the vertical blend. Reuse each row across all enlarged scanlines.
    uint16_t rows[2][206];
    int cached[2]={-1,-1};
    for(int y=0;y<=h;y++){
        float v=(y+top+.5f-y0)*sh/b->h;
        int py=(int)mv_limit((v-.5f)*256,0,(sh-1)*256);
        int f=py&255;
        int sy=py>>8,sy1=sy+1<sh?sy+1:sy;
        for(int row=sy;row<=sy1;row++){
            int slot=row&1;
            if(cached[slot]==row)continue;
            cached[slot]=row;
            const unsigned char *p=base+row*WORD_W;
            uint16_t *line=rows[slot];
            for(int x=0;x<=w;x++){
                int a=p[sx[x]];
                line[x]=(a<<8)+(p[next[x]]-a)*mix[x];
            }
        }
        const uint16_t *u=rows[sy&1],*v1=rows[sy1&1];
        uint32_t *dst=mv_line(s,top+y)+left;
        uint32_t *low=mv_line(s,top+y+edge)+left;
        for(int x=0;x<=w;x++){
            int k=(u[x]*(256-f)+v1[x]*f+32768)>>16;
            if(k>128){
                low[x+edge]=shadow;
                if(edge==4)low[x+2]=glint;
            }
            if(k>14)dst[x]=ink[k];
        }
    }
}
static void mv_draw(Surface *s,int side,double stamp,int level){
    playing.settled[side]=playing.clear[side]=1;
    int n=solo.count;
    double ms=solo.at+(playing.moving?(stamp-solo.when)*1000.:0.);
    const Syllable *end=solo.cue+n-1;
    float elapsed=(float)(ms-solo.cue[0].begin);
    float span=end->end-solo.cue[0].begin;
    float t=elapsed*.001f;
    float intro=mv_limit(span*.23f,75,430);
    // Tie the entire composition to the playhead, including fades on seek.
    // A short incoming line must be readable from its first frame.
    float settle=ease01((elapsed+75)/intro);
    float vanish=span<1400?0:ease01(1.f+(float)(ms-end->end)/145.f);
    float light=.55f+.45f*settle-.28f*vanish;
    movie.active=side;
    mv_sky(s,level,fmaxf(0,t),light);
    int i=0;
    while(i+1<n && ms>=solo.cue[i+1].begin)i++;
    Syllable *cur=solo.cue+i;
    float dur=cur->end-cur->begin;
    float phase=cap01((float)(ms-cur->begin)/dur);
    float hop=cap01(1.f+(float)(ms-cur->end)/fminf(222,dur*.78f));
    int connected=i+1<n && solo.cue[i+1].begin-cur->end<180 && movie.glyph[i+1].row==movie.glyph[i].row;
    float lift=connected?4*hop*(1-hop):0;
    float pulse=sinf(phase*3.141593f);
    MVBox boxes[HOPS];
    int entry=mv_shots[movie.id].entrance;
    for(int j=0;j<n;j++){
        MVBox b=movie.glyph[j];
        float u=(j+.5f)/n;
        float delay=entry==3?fabsf(2*u-1):u;
        float sweep=1-ease01((elapsed+50-intro*delay*.31f)/(.77f*intro));
        float grow=1.f;
        switch(entry){
          case 0:b.y+=sweep*34;break;
          case 1:b.x+=(368-b.x)*sweep*.16f; b.y-=sweep*21;break;
          case 2:b.x+=(b.row&1?33:-33)*sweep;break;
          case 3:grow-=sweep*.27f; b.y+=sweep*32*(u-.5f);break;
          case 4:b.y+=sweep*(j%2?24:-24);break;
          default:b.x+=sweep*29;b.y+=sweep*18;break;
        }
        float energy=j==i?pulse:0;
        float focus=j==i?1.f:j<i?.23f:.06f;
        grow+=.048f*energy;
        b.w*=grow;b.h*=grow;
        b.y+=2.4f*sinf(t*2.02f+u*4)-8.2f*energy-vanish*12;
        b.x=mv_limit(b.x,b.w*.5f+9,MV_W-b.w*.5f-9);
        boxes[j]=b;
        float brightness=(j<i?.89f:j==i?1.f:.69f)*(1-(span<1400?.15f:.46f)*sweep)*(1-.21f*vanish);
        mv_ink(s,&b,j,focus,brightness,level);
    }
    if(!pet_ready || ms<solo.cue[0].begin-200.0 || ms>end->end+360)return;
    float fade=ease01((float)(ms-solo.cue[0].begin+110)/130)*ease01((float)(end->end+360-ms)/310);
    if(i+1<n && !connected)fade*=ease01((float)(cur->end-ms)/fminf(110,dur*.45f));
    if(i && (movie.glyph[i-1].row!=boxes[i].row || cur->begin-cur[-1].end>=180))
        fade*=ease01((float)(ms-cur->begin)/fminf(100,dur*.45f));
    if(fade<.01f)return;
    float cx=boxes[i].x;
    float floor_y=boxes[i].y-boxes[i].h*.5f;
    if(connected){
        float dest=boxes[i+1].y-boxes[i+1].h*.5f;
        cx+=(boxes[i+1].x-cx)*ease01(hop);
        floor_y+=(dest-floor_y)*ease01(hop);
    }
    // Smoothly anticipate adjacent tall glyphs. A hard horizontal cut
    // makes the pet jump in Y the instant its edge crosses a tall letter.
    float ceiling=4;
    float original=floor_y;
    for(int k=0;k<n;k++){
        float dx=fabsf(boxes[k].x-cx)-boxes[k].w*.5f;
        float influence=ease01((60.f-dx)/43.f);
        if(boxes[k].row==boxes[i].row){
            float target=boxes[k].y-boxes[k].h*.5f;
            floor_y=fminf(floor_y,original+influence*(target-original));
        }else if(boxes[k].row+1==boxes[i].row)
            ceiling=fmaxf(ceiling,boxes[k].y+boxes[k].h*.5f+6);
    }
    float edge=mv_limit(floor_y-ceiling-5,34,85);
    float squash=.082f*expf(-phase*10.f)*sinf(phase*18.f)-.027f*lift;
    float h=edge*(1.f-squash),w=edge*(1.f+.5f*squash);
    float y=fmaxf(ceiling,floor_y-h-3-16*lift-1.5f*sinf(t*4.5f));
    float mid=SONG_X+mv_limit(cx,55,MV_W-55);
    y=MV_TOP+mv_limit(y,6,MV_H-h-8);
    mv_damage((int)mid-SONG_X-56,(int)y-MV_TOP-2,113,(int)h+6);
    pet_draw_at(s,i,phase,ms,cur,connected,hop,lift,edge,w,h,mid,y,fade,level,
                (int)mid-PET_PATCH/2);
}

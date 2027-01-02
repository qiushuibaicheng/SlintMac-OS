/* LinkPad-only KMS strip. Included in rkdisplay.c after the plane helpers.
 * All functions run on the same thread as display_frame/display_close.
 * Two mapped dumb buffers avoid changes to a plane being scanned out. */
#pragma once
#include <sys/stat.h>
#include "rklink_crop.h"

struct key_rect { int x,y,w,h; };
struct bar_surface {
    uint32_t fb,height,pitch;
    uint8_t *map;
    size_t size;
    int x,y,touch;
    unsigned generation,rows;
    struct key_rect lit;
};
static struct bar_surface bar_buffers[2];
static int bar_active=-1;
static unsigned bar_visible;
static uint32_t *bar_pixels;
static unsigned bar_rows,bar_generation,bar_damage;
static int cursor_x=-1,cursor_y=-1,cursor_pending,cursor_touch;
static struct key_rect key;
static int key_pending;
static const struct rklink_crop full_desktop={0,0,RKLINK_UNIT,RKLINK_UNIT};
static struct rklink_crop viewport={0,0,RKLINK_UNIT,RKLINK_UNIT},requested_crop;
static int crop_pending,crop_result=-1;

/* Fit the desktop in the remaining space independently of the NV12 crop.
 * The pointer projection in linkpad_session.panel_layout uses the same math. */
static void remote_fit(uint64_t v[N],unsigned rows)
{
    uint64_t available=base.orig[H]-rows;
    if(v[H]>available){
        uint64_t h=available&~1ULL;
        v[W]=(v[W]*h/v[H])&~1ULL;
        v[H]=h;
        v[X]=(base.orig[W]-v[W])/2;
    }
    v[Y]=(base.orig[H]-v[H])/2;
    if(v[Y]+v[H]>available) v[Y]=available-v[H];
}

static void bar_release(struct bar_surface *p,int visible)
{
    if(p->map) munmap(p->map,p->size);
    if(p->fb && !visible) drmModeRmFB(fd,p->fb);
    *p=(struct bar_surface){0};
}

static int bar_alloc(struct bar_surface *p,uint32_t height)
{
    if(p->fb && p->height==height) return 0;
    bar_release(p,0);
    struct drm_mode_create_dumb bo={.width=2048,.height=height,.bpp=32};
    if(drmIoctl(fd,DRM_IOCTL_MODE_CREATE_DUMB,&bo)) return -1;
    struct drm_mode_map_dumb addr={.handle=bo.handle};
    if(!drmIoctl(fd,DRM_IOCTL_MODE_MAP_DUMB,&addr) && bo.pitch>=8192 &&
       bo.size>=(uint64_t)bo.pitch*height){
        void *ptr=mmap(NULL,bo.size,PROT_READ|PROT_WRITE,MAP_SHARED,fd,addr.offset);
        if(ptr!=MAP_FAILED){
            uint32_t hs[4]={bo.handle},ps[4]={bo.pitch},off[4]={0},id=0;
            if(!drmModeAddFB2(fd,2048,height,DRM_FORMAT_ARGB8888,hs,ps,off,&id,0)){
                *p=(struct bar_surface){.fb=id,.height=height,.pitch=bo.pitch,
                                        .map=ptr,.size=bo.size,.x=-1,.y=-1};
                if(height==1536) memset(ptr,0,bo.size);
            }else munmap(ptr,bo.size);
        }
    }
    struct drm_mode_destroy_dumb destroy={.handle=bo.handle};
    drmIoctl(fd,DRM_IOCTL_MODE_DESTROY_DUMB,&destroy);
    return p->fb ? 0:-1;
}

enum { ARROW=39, RING=95 };
static uint32_t arrow[ARROW][ARROW];
static uint32_t ring[RING][RING];

static int within(const int points[][2],int x,int y)
{
    int inside=0;
    for(int i=0,j=6;i<7;j=i++){
        int xi=4*points[i][0],yi=4*points[i][1];
        int xj=4*points[j][0],yj=4*points[j][1];
        if((yi>y)!=(yj>y) && x<(xj-xi)*(y-yi)/(yj-yi)+xi) inside=!inside;
    }
    return inside;
}

static void arrow_init(void)
{
    static const int outer[][2]={{0,0},{0,33},{9,25},{16,39},{24,35},{17,22},{32,22}};
    static const int inner[][2]={{2,4},{2,29},{10,22},{17,36},{21,34},{14,20},{26,20}};
    for(int y=0;y<ARROW;y++) for(int x=0;x<ARROW;x++){
        unsigned alpha=0,value=0;
        for(int sy=4*y;sy<4*y+4;sy++) for(int sx=4*x;sx<4*x+4;sx++){
            if(!within(outer,sx,sy)) continue;
            alpha+=255;
            value+=within(inner,sx,sy)?17:255;
        }
        arrow[y][x]=((alpha/16)<<24)|(value/16)*0x10101u;
    }
    /* Premultiplied, translucent outline. The actual target stays visible. */
    for(int y=0;y<RING;y++) for(int x=0;x<RING;x++){
        int dx=x-RING/2,dy=y-RING/2,d=dx*dx+dy*dy;
        ring[y][x]=d>46*46 ? 0 : d>44*44 ? 0x55091425 :
                   d>41*41 ? 0xd6c1d0d6 : d>39*39 ? 0x9019588b : 0x12060b11;
    }
}

static void sprite(struct bar_surface *p,int x,int y,int touch,int clear)
{
    if(x<0 || y<0 || x>=2048 || y>=1536) return;
    int side=touch ? RING : ARROW;
    if(touch){ x-=RING/2; y-=RING/2; }
    int left=x<0?-x:0, right=x+side>2048?2048-x:side;
    size_t bytes=(size_t)(right-left)*4;
    for(int j=y<0?-y:0;j<side && y+j<1536-(int)bar_rows;j++){
        uint8_t *dest=p->map+(size_t)(y+j)*p->pitch+(x+left)*4;
        if(clear) memset(dest,0,bytes);
        else memcpy(dest,(touch?ring[j]:arrow[j])+left,bytes);
    }
}

/* A new layout refreshes both surfaces once. For full-height cursor buffers
 * erase any strip vacated by a shorter bar, even on the inactive surface. */
static void bar_refresh(struct bar_surface *p)
{
    if(p->generation==bar_generation) return;
    if(p->height==1536 && p->rows>bar_rows)
        memset(p->map+(size_t)(1536-p->rows)*p->pitch,0,(size_t)(p->rows-bar_rows)*p->pitch);
    /* Input and candidates touch only the top of an unchanged keyboard.
     * A newly allocated surface or a skipped generation needs every row. */
    int patch=bar_damage && p->rows==bar_rows && p->generation+1==bar_generation;
    for(unsigned y=0;y<(patch?bar_damage:bar_rows);y++)
        memcpy(p->map+(size_t)(y+p->height-bar_rows)*p->pitch,bar_pixels+y*2048,8192);
    p->generation=bar_generation;
    p->rows=bar_rows;
    /* Both surfaces can be refreshed before the next press. A hit wholly
     * overwritten by the header must be eligible for a new tint, even when
     * the very next tap lands on exactly the same button. */
    if(!patch || p->lit.y+p->lit.h<=1536-(int)bar_rows+(int)bar_damage)
        p->lit=(struct key_rect){0};
}

/* The touch zones meet at their edges. Tint only the rounded key face,
 * leaving its shadow, gutters and legends intact on either skin. */
static void tablet_press(struct bar_surface *p,struct key_rect r)
{
    /* Per scanline inset of a 22 px corner, measured at pixel centres. */
    static const uint8_t arc[22]={17,14,12,10,9,7,6,5,5,4,3,3,2,2,1,1,1};
    int main_row=r.y>=1536-RKLINK_KEYBOARD_ROWS+176;
    int top=r.y+5,bottom=r.y+r.h-(main_row?9:5);
    if(r.w<56 || bottom-top<44) return;
    /* Sample above the label once per press, from the untinted RAM image. */
    uint32_t face=bar_pixels[(size_t)(top+6+bar_rows-1536)*2048+r.x+r.w/2];
    int accent=(face&255)>185 && (face&255)>((face>>16)&255)+55;
    int light=!accent && ((face>>8)&255)>=130;
    unsigned tr=accent?49:light?98:138, tg=accent?41:light?112:135, tb=accent?169:255;
    for(int y=top;y<bottom;y++){
        int edge=y-top<bottom-1-y ? y-top : bottom-1-y;
        int pad=6+(edge<22 ? arc[edge]:0);
        const uint32_t *src=bar_pixels+(size_t)(y+bar_rows-1536)*2048+r.x;
        uint32_t *dst=(uint32_t *)(p->map+(size_t)(y+p->height-1536)*p->pitch)+r.x;
        for(int x=pad;x<r.w-pad;x++){
            uint32_t pixel=src[x];
            unsigned red=(pixel>>16)&255,green=(pixel>>8)&255,blue=pixel&255;
            /* Reduce the tint towards the ink colour, including antialiasing. */
            unsigned weight=accent ? 255-green : (light ? green:255-green)>>1;
            red=(red*(256-weight)+tr*weight)>>8;
            green=(green*(256-weight)+tg*weight)>>8;
            blue=(blue*(256-weight)+tb*weight)>>8;
            dst[x]=0xff000000u|(red<<16)|(green<<8)|blue;
        }
    }
}

/* Both restore and tint read only normal cached RAM, never the scanout map. */
static void key_paint(struct bar_surface *p,struct key_rect r,int highlight)
{
    if(!r.w) return;
    if(highlight && (bar_rows==RKLINK_KEYBOARD_ROWS || bar_rows==RKLINK_BAR_MAX)){
        tablet_press(p,r);
        return;
    }
    for(int y=r.y;y<r.y+r.h;y++){
        const uint32_t *src=bar_pixels+(size_t)(y+bar_rows-1536)*2048+r.x;
        uint32_t *dst=(uint32_t *)(p->map+(size_t)(y+p->height-1536)*p->pitch)+r.x;
        if(!highlight){ memcpy(dst,src,(size_t)r.w*4); continue; }
        for(int x=0;x<r.w;x++){
            uint32_t pixel=src[x];
            unsigned red=(pixel>>16)&255,green=(pixel>>8)&255,blue=pixel&255;
            if(red+green+blue>84 && green<200){
                unsigned weight=green<128?192:(200-green)*192/72;
                red=(red*(256-weight)+35*weight)>>8;
                green=(green*(256-weight)+132*weight)>>8;
                blue=(blue*(256-weight)+255*weight)>>8;
                pixel=0xff000000u|(red<<16)|(green<<8)|blue;
            }
            dst[x]=pixel;
        }
    }
}

/* Reuse both ARGB surfaces across gestures and damage just the old and new
 * cursor rectangles. Never read back a mapped scanout buffer. */
static int bar_commit(const uint64_t *video,int count)
{
    /* On a full-height remote desktop there is no toolbar to crop to.
     * Restore the unused plane on release, keeping the buffers for reuse. */
    unsigned height=cursor_x<0 && (!cursor_touch || !bar_rows) ? bar_rows : 1536;
    if(!height){
        int rc=bar_active<0 ? (video?commit(video,count,NULL,NULL,0):0)
                            : commit(video,count,&spare,spare.orig,0);
        if(!rc) bar_active=-1;
        return rc;
    }
    if(!spare.id || !spare.argb || !spare.prop[KEY] || !spare.prop[Z]) return -1;
    int index=bar_active==0?1:0;
    struct bar_surface *p=&bar_buffers[index];
    if(bar_alloc(p,height)) return -1;
    if(height==1536) sprite(p,p->x,p->y,p->touch,1);
    bar_refresh(p);
    if(memcmp(&p->lit,&key,sizeof(key))){
        key_paint(p,p->lit,0);
        key_paint(p,key,1);
        p->lit=key;
    }
    if(height==1536){
        static int initialized;
        if(!initialized){ arrow_init(); initialized=1; }
        sprite(p,cursor_x,cursor_y,cursor_touch,0);
        p->x=cursor_x; p->y=cursor_y; p->touch=cursor_touch;
    }
    /* Keep the allocation for the next touch but scan just the toolbar
     * between gestures. Avoid fetching a full transparent 2K plane at 60Hz. */
    unsigned visible=cursor_x<0 && bar_rows ? bar_rows : height;
    uint64_t v[N]={[FB]=p->fb,[CRTC]=base.orig[CRTC],
        [X]=0,[Y]=base.orig[H]-visible,[W]=2048,[H]=visible,
        [SY]=(uint64_t)(height-visible)<<16,
        [SW]=2048u<<16,[SH]=(uint64_t)visible<<16,
        [COLOR]=spare.orig[COLOR],[Z]=2,[ALPHA]=65535};
    if((bar_active<0 || bar_buffers[bar_active].height!=height || bar_visible!=visible || count>1)
       && commit(video,count,&spare,v,1)){
        if(visible==height) return -1;
        v[Y]=base.orig[H]-height; v[H]=visible=height;
        v[SY]=0; v[SH]=(uint64_t)height<<16;
        if(commit(video,count,&spare,v,1)) return -1;
    }
    if(commit(video,count,&spare,v,0)) return -1;
    bar_visible=visible;
    bar_active=index;
    return 0;
}

static int bar_update(int source,int height,int patch,const uint64_t *frame,int count);
static struct { int source,height,rows,ok; } frame_header;

/* The synchronous display_frame call below reaches remote_commit with the
 * new FB already imported. Attach header damage there, so a key + IME +
 * video update needs only one blocking atomic commit. Layout changes use
 * the separate full-bar path, which also computes a new video rectangle. */
int display_remote_frame(AVFrame *f,int source,int height,int patch,int *patched)
{
    *patched=-1;
    if(!bar_pixels || height!=(int)bar_rows || patch<=0 || patch>=height)
        return display_frame(f);
    frame_header.source=source;
    frame_header.height=height;
    frame_header.rows=patch;
    frame_header.ok=0;
    int rc=display_frame(f);
    frame_header.rows=0;
    *patched=frame_header.ok;
    return rc;
}

static int remote_commit(const uint64_t *video,int count)
{
    if(frame_header.rows){
        frame_header.ok=!bar_update(frame_header.source,frame_header.height,
                                    frame_header.rows,video,count);
        if(frame_header.ok) return 0;
        /* A failed header update must not prevent presentation of the frame. */
    }
    if(cursor_pending || key_pending){
        int moved=cursor_pending;
        cursor_pending=key_pending=0;
        if(!bar_commit(video,count)) return 0;
        /* An overlay allocation failure cannot take down the video. */
        if(moved){
            cursor_x=cursor_y=-1; cursor_touch=0;
            puts("{\"event\":\"cursor\",\"ok\":false}");
        }
    }
    return commit(video,count,NULL,NULL,0);
}

void display_remote_crop_stage(int x,int y,int w,int h)
{
    requested_crop=(struct rklink_crop){x,y,w,h};
    crop_pending=1;
    crop_result=-1;
}

int display_remote_crop_status(void)
{
    return crop_result;
}

static void remote_reset_crop(void)
{
    viewport=full_desktop;
    puts("{\"event\":\"crop_reset\"}");
}

/* Only SRC_* changes when the host picture is stationary. A failed atomic
 * commit must never advance the input mapping or replace the retained FB. */
static int remote_try_crop(const AVFrame *f,uint64_t v[N],struct rklink_crop crop)
{
    if(rklink_crop_rect(crop,f->width,f->height,&v[SX],&v[SY],&v[SW],&v[SH])) return -1;
    int resize=!live[FB] || memcmp(live+X,v+X,(CRTC-X)*sizeof(uint64_t));
    if(!resize && v[FB]==live[FB] && !cursor_pending && !key_pending) return 0;
    if(resize && commit(v,CRTC,NULL,NULL,1)) return -1;
    return remote_commit(v,resize?CRTC:1);
}

int display_remote_crop(int x,int y,int w,int h)
{
    struct rklink_crop crop={x,y,w,h};
    crop_pending=0;
    crop_result=-1;
    if(fd<0 || !held || !live[FB] || sliding) return -1;
    uint64_t v[N];
    memcpy(v,live,sizeof v);
    if(remote_try_crop(held,v,crop)){
        /* A rejected zoom must not strand the gesture's cursor-hide command. */
        if(cursor_pending || key_pending) remote_commit(NULL,0);
        return -1;
    }
    memcpy(live,v,sizeof live);
    viewport=crop;
    crop_result=0;
    return 0;
}

/* Same-size frames still take the FB_ID-only fast path. If a new scale is
 * rejected, keep the previous view. An encoder resolution drop can make
 * even that scale impossible: retry uncropped and notify the input owner
 * only after the full desktop was actually presented. */
static int remote_present(const AVFrame *f,uint64_t v[N])
{
    if(crop_pending){
        crop_pending=0;
        if(!remote_try_crop(f,v,requested_crop)){
            viewport=requested_crop;
            crop_result=0;
            return 0;
        }
    }
    if(!remote_try_crop(f,v,viewport)) return 0;
    if(viewport.w==RKLINK_UNIT || remote_try_crop(f,v,full_desktop)) return -1;
    remote_reset_crop();
    return 0;
}

void display_remote_flash(int x,int y,int w,int h,int with_frame)
{
    if(!bar_pixels || !bar_rows || bar_active<0) return;
    struct key_rect next={0};
    if(w){
        if(x<0 || x>=2048 || y<1536-(int)bar_rows || y>=1536 ||
           w<0 || w>2048-x || h<=0 || h>1536-y) return;
        next=(struct key_rect){x,y,w,h};
    }
    if(!memcmp(&key,&next,sizeof(key))) return;
    key=next;
    key_pending=with_frame;
    if(!with_frame && bar_commit(NULL,0)) key=(struct key_rect){0};
}

int64_t display_previous_refresh(void)
{
    uint64_t seq,ns;
    return drmCrtcGetSequence(fd,base.orig[CRTC],&seq,&ns) ? 0 : (int64_t)(ns/1000);
}

void display_remote_cursor(int x,int y,int touch,int with_frame)
{
    if(x<0 || x>=2048 || y<0 || y>=1536) x=y=-1;
    if(cursor_x==x && cursor_y==y && cursor_touch==touch) return;
    cursor_x=x; cursor_y=y; cursor_touch=touch;
    cursor_pending=with_frame;
    if(!with_frame && bar_commit(NULL,0)){
        cursor_x=cursor_y=-1; cursor_touch=0;
        puts("{\"event\":\"cursor\",\"ok\":false}");
    }
}

/* Input is a single, unlinked memfd with RGBA rows. pread prevents SIGBUS
 * if a producer changes its size. Update both planes in the same atomic
 * commit, including when a stationary PC sends no new video frames. */
static int bar_update(int source,int height,int patch,const uint64_t *frame,int count)
{
    if(height<0 || height>RKLINK_BAR_MAX || (height && !live[FB])) return -1;
    uint64_t shifted[N];
    memcpy(shifted,live,sizeof(shifted));
    int reset_crop=0;
    if(live[FB] && (unsigned)height!=bar_rows){
        if(!held || layout(held,live[FB],shifted)) return -1;
        remote_fit(shifted,height);
        /* Only the destination changed. Keep the same visible source when
         * switching keyboards, unless the larger target exceeds VOP limits. */
        memcpy(shifted+SX,live+SX,4*sizeof(uint64_t));
        if(viewport.w!=RKLINK_UNIT && commit(shifted,CRTC,NULL,NULL,1)){
            shifted[SX]=shifted[SY]=0;
            shifted[SW]=(uint64_t)held->width<<16;
            shifted[SH]=(uint64_t)held->height<<16;
            reset_crop=1;
        }
    }
    int move=reset_crop || memcmp(shifted+X,live+X,4*sizeof(uint64_t))!=0;
    const uint64_t *video=move ? shifted:NULL;
    if(!height){
        if(bar_active>=0 && commit(video,CRTC,&spare,spare.orig,0)) return -1;
        if(move && bar_active>=0){
            memcpy(live,shifted,sizeof(live));
            if(reset_crop) remote_reset_crop();
        }
        bar_active=-1;
        cursor_x=cursor_y=-1; cursor_touch=0;
        cursor_pending=key_pending=0;
        key=(struct key_rect){0};
        free(bar_pixels);
        bar_pixels=NULL;
        bar_rows=bar_damage=0;
        for(int i=0;i<2;i++) bar_release(&bar_buffers[i],0);
        return 0;
    }
    if(source<3 || !spare.id || !spare.argb || !spare.prop[KEY] || !spare.prop[Z]) return -1;
    struct stat status;
    if(fstat(source,&status) || !S_ISREG(status.st_mode) || status.st_nlink ||
       status.st_size<8192LL*height || status.st_size>8192LL*RKLINK_BAR_MAX ||
       fcntl(source,F_GET_SEALS)<0) return -1;
    if(!bar_pixels || height!=(int)bar_rows || patch<=0 || patch>=height) patch=0;
    int rows=patch?patch:height;
    uint32_t *pixels=malloc((size_t)8192*rows);
    if(!pixels) return -1;
    size_t bytes=(size_t)8192*rows;
    for(size_t n=0;n<bytes;){
        ssize_t count=pread(source,(uint8_t*)pixels+n,bytes-n,(off_t)n);
        if(count<0 && errno==EINTR) continue;
        if(count<=0){ free(pixels); return -1; }
        n+=(size_t)count;
    }
    for(int i=0;i<rows*2048;i++) pixels[i]=0xff000000u|(__builtin_bswap32(pixels[i])>>8);
    uint32_t *previous=bar_pixels;
    unsigned old_rows=bar_rows;
    struct key_rect old_key=key;
    /* Keep a lit letter during preedit. Invalidate feedback on an edited
     * header or a layout change; bar_commit restores each buffer's old lit
     * rectangle before painting a different one. */
    if(!patch || key.y<1536-height+patch) key=(struct key_rect){0};
    if(patch){
        /* Keep the old header available for rollback until the commit succeeds. */
        for(int i=0;i<rows*2048;i++){
            uint32_t prior=bar_pixels[i]; bar_pixels[i]=pixels[i]; pixels[i]=prior;
        }
    }else bar_pixels=pixels;
    bar_rows=height; bar_damage=patch; bar_generation++;
    if(bar_commit(frame?frame:video,frame?count:(move?CRTC:0))){
        if(patch) memcpy(previous,pixels,bytes);
        free(pixels);
        bar_pixels=previous; bar_rows=old_rows; bar_damage=0; bar_generation++;
        key=old_key;
        return -1;
    }
    cursor_pending=key_pending=0;
    if(move) memcpy(live,shifted,sizeof(live));
    if(reset_crop) remote_reset_crop();
    free(patch ? pixels : previous);
    /* After the blocking commit the old front buffer is safe to initialize.
     * This keeps even the first key press a strictly local update. */
    struct bar_surface *back=&bar_buffers[1-bar_active];
    if(!bar_alloc(back,bar_buffers[bar_active].height)) bar_refresh(back);
    return 0;
}

int display_remote_bar(int source,int height,int patch)
{
    return bar_update(source,height,patch,NULL,0);
}

static void remote_bar_close(void)
{
    viewport=full_desktop;
    crop_pending=0;
    crop_result=-1;
    display_remote_bar(-1,0,0);
    free(bar_pixels);
    bar_pixels=NULL;
    for(int i=0;i<2;i++) bar_release(&bar_buffers[i],i==bar_active);
    bar_active=-1;
}

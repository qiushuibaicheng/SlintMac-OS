/* LinkPad's viewport is relative to the complete decoded desktop. Never
 * accumulate rounding from one MPP frame (or keyboard layout) to the next. */
#pragma once
#include <stdint.h>

enum { RKLINK_UNIT=1000000, RKLINK_MIN_SPAN=RKLINK_UNIT/4 };
struct rklink_crop { int x,y,w,h; };

static inline int rklink_crop_valid(struct rklink_crop r)
{
    return r.w>=RKLINK_MIN_SPAN && r.w<=RKLINK_UNIT && r.h==r.w &&
           r.x>=0 && r.y>=0 && r.x<=RKLINK_UNIT-r.w && r.y<=RKLINK_UNIT-r.h;
}

/* NV12 uses one UV pair per 2x2 block. Round the size once, then position
 * it along the remaining travel. Panning never changes the size, both
 * edges stay reachable, and padding outside the visible frame stays out.
 * Results are the 16.16 source properties expected by DRM. */
static inline void rklink_crop_axis(unsigned extent,unsigned start,unsigned span,
                                    uint64_t *origin,uint64_t *size)
{
    uint64_t pixels=2*(((uint64_t)extent*span+RKLINK_UNIT)/(2*RKLINK_UNIT));
    unsigned travel=RKLINK_UNIT-span;
    uint64_t first=travel ? 2*(((extent-pixels)*start+travel)/(2*travel)) : 0;
    *origin=first<<16;
    *size=pixels<<16;
}

static inline int rklink_crop_rect(struct rklink_crop r,int width,int height,
                                   uint64_t *x,uint64_t *y,uint64_t *w,uint64_t *h)
{
    if(!rklink_crop_valid(r) || width<32 || height<32 || width>1920 || height>1920 ||
       ((width|height)&1)) return -1;
    rklink_crop_axis(width,r.x,r.w,x,w);
    rklink_crop_axis(height,r.y,r.h,y,h);
    return 0;
}

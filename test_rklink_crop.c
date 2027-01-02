/* gcc -std=c11 -O2 -Wall -Wextra -Werror test_rklink_crop.c -o test-crop
 * Pure source geometry. No display, codecs, input device or network. */
#undef NDEBUG
#include <assert.h>
#include <limits.h>
#include "rklink_crop.h"

static void bounds(int w,int h,int span)
{
    int travel=RKLINK_UNIT-span;
    uint64_t x,y,width,height,first_w=0,first_h=0,prev_x=0,prev_y=0;
    for(int i=0;i<=128;i++){
        int offset=i*travel/128;
        struct rklink_crop r={offset,travel-offset,span,span};
        assert(!rklink_crop_rect(r,w,h,&x,&y,&width,&height));
        assert(!((x|y|width|height)&0x1ffff)); /* even 16.16 source edges */
        assert(width>0 && height>0);
        assert(x+width<=((uint64_t)w<<16) && y+height<=((uint64_t)h<<16));
        if(i==0){
            assert(x==0 && y+height==((uint64_t)h<<16));
            first_w=width;
            first_h=height;
        }else{
            assert(x>=prev_x && y<=prev_y);
            assert(width==first_w && height==first_h);
        }
        if(i==128) assert(y==0 && x+width==((uint64_t)w<<16));
        prev_x=x;
        prev_y=y;
    }
}

int main(void)
{
    const struct rklink_crop half={250000,250000,500000,500000};
    uint64_t x,y,width,height;
    assert(!rklink_crop_rect(half,1920,1080,&x,&y,&width,&height));
    assert(x==480u<<16 && y==270u<<16 && width==960u<<16 && height==540u<<16);
    /* Same normalized center on an adaptive-resolution stream. */
    assert(!rklink_crop_rect(half,1280,720,&x,&y,&width,&height));
    assert(x==320u<<16 && y==180u<<16 && width==640u<<16 && height==360u<<16);
    const struct rklink_crop invalid[]={
        {-1,0,500000,500000},{0,500001,500000,500000},{1,0,1000000,1000000},
        {0,0,249999,249999},{0,0,250000,250001},{0,0,1000001,1000001},
        {INT_MAX,0,INT_MAX,INT_MAX},{0,INT_MIN,INT_MIN,INT_MIN},
    };
    for(unsigned i=0;i<sizeof invalid/sizeof *invalid;i++)
        assert(rklink_crop_rect(invalid[i],1920,1080,&x,&y,&width,&height));
    assert(rklink_crop_rect(half,31,32,&x,&y,&width,&height));
    assert(rklink_crop_rect(half,1280,721,&x,&y,&width,&height));
    assert(rklink_crop_rect(half,1922,1080,&x,&y,&width,&height));
    assert(x==320u<<16 && y==180u<<16 && width==640u<<16 && height==360u<<16);
    int spans[]={250000,250001,333333,500000,567891,999999,1000000};
    for(unsigned i=0;i<sizeof spans/sizeof *spans;i++){
        bounds(32,32,spans[i]);
        bounds(640,360,spans[i]);
        bounds(854,480,spans[i]);
        bounds(1366,768,spans[i]);
        bounds(1920,1080,spans[i]);
        bounds(1080,1920,spans[i]);
    }
    return 0;
}

/* Offline ABI test. Feed this a loopback URL serving at least 3 MiB of
 * deterministic bytes b[i] = (i * 71 + (i >> 12)) & 255, with HTTP ranges.
 * No service stop, credentials, display or video decoder required. */
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <libavformat/avformat.h>
#include <libavutil/time.h>
#define US av_gettime_relative
#include "dash_io.h"

static int running(void *p){(void)p;return 0;}
static void check_bytes(AVIOContext *io,int64_t pos,int count){
    unsigned char block[21029];
    assert(avio_seek(io,pos,SEEK_SET)==pos);
    while(count>0){
        int n=FFMIN((int)sizeof(block),count);
        assert(avio_read(io,block,n)==n);
        for(int i=0;i<n;i++,pos++)
            assert(block[i]==(unsigned char)(pos*71+(pos>>12)));
        count-=n;
    }
}
int main(int argc,char **argv){
    assert(argc==2 && !strncmp(argv[1],"http://127.0.0.1:",17));
    av_log_set_level(AV_LOG_QUIET);
    for(int pass=0;pass<4;pass++){
        DashIO d={0};
        AVFormatContext *fmt=avformat_alloc_context();
        assert(fmt);
        fmt->interrupt_callback.callback=running;
        AVDictionary *opt=NULL;
        av_dict_set(&opt,"protocol_whitelist","http,tcp",0);
        av_dict_set(&opt,"rw_timeout","3000000",0);
        assert(!dash_io(&d,fmt,argv[1],0,opt));
        av_dict_free(&opt);
        assert(d.hit==(pass>0));
        assert(avio_size(fmt->pb)>=3*1024*1024);
        check_bytes(fmt->pb,0,pass?2700000:2350000);
        check_bytes(fmt->pb,3701,87000);
        check_bytes(fmt->pb,2070001,201000);
        check_bytes(fmt->pb,2700011,94331);
        check_bytes(fmt->pb,8,102401);
        fmt->pb=NULL;
        avformat_free_context(fmt);
        dash_close(&d);
    }
    puts("DASH prefix, continuation and seek bytes OK");
}

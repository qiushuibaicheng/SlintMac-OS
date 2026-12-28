// Linux AArch64, offscreen only. See load_assets for the two fixture profiles.
// gcc -O3 -DWINDOW_FX -fopenmp -pthread -ffunction-sections -fdata-sections
//     -Inative -I/usr/include/libdrm benchmarks/bench_mv.c -Wl,--gc-sections -l:libzstd.so.1 -lm -o clip
#define main rkstage_main
#include "rkstage.c"
#undef main

static int load_assets(int no_pet){
    if(no_pet){
        struct stat st;
        if(!lstat("lyric-pet.zst",&st) || errno!=ENOENT){
            fputs("--no-pet requires a directory without lyric-pet.zst\n",stderr);
            return 2;
        }
        mv_load_for_owner(geteuid());
    }else{
        pet_load();
        if(!pet_ready){
            fputs("missing, unsafe or invalid lyric-pet.zst\n",stderr);
            return 2;
        }
        mv_load();
    }
    if(!movie.ready){
        fputs("missing, unsafe or invalid lyric-scenes.zst\n",stderr);
        return 2;
    }
    // The production renderer falls back to a blank plate on decode errors.
    // Reject every blank plate here, even when the input uses only one layout.
    for(int j=0;j<9;j++){
        int i=0;
        while(i<MV_PX && !movie.scenes[j][i])i++;
        if(i==MV_PX){
            fprintf(stderr,"empty or invalid scene %d\n",j);
            return 5;
        }
    }
    return 0;
}

int main(int argc,char **argv){
    int no_pet=0,frames=0;
    for(int i=1;i<argc;i++){
        if(!no_pet && !strcmp(argv[i],"--no-pet")){no_pet=1;continue;}
        char *end;
        long n=strtol(argv[i],&end,10);
        if(frames || *end || n<1 || n>480){
            fputs("usage: clip [--no-pet] [1..480]\n",stderr);
            return 9;
        }
        frames=(int)n;
    }
    if(!frames)frames=1;
    int failure=load_assets(no_pet);
    if(failure)return failure;
    Surface buf={.pitch=W*4,.map=calloc(H,W*4)};
    uint8_t *sides[2]={buf.map,calloc(H,W*4)};
    if(!sides[1])return 2;
    unsigned char *data=malloc(5*WORD_SIZE+sizeof(solo.cue));
    playing.accent=0x7ad6ff;playing.words=1;
    if(!data||!buf.map)return 2;
    int count=0;
    for(int id;(id=getchar())!=EOF;){
        if(fread(data,5*WORD_SIZE+sizeof(solo.cue),1,stdin)!=1)return 3;
        memcpy(playing.masks+WORD_SIZE,data,5*WORD_SIZE);
        lyrics_cues(data+5*WORD_SIZE);
        mv_plan(id);
        if(!movie.on)return 4;
        int n=solo.count;
        for(int j=0;j<n;j++){
            MVBox b=movie.glyph[j];
            if(b.x-b.w*.5f<0||b.x+b.w*.5f>MV_W||b.y-b.h*.5f<0||b.y+b.h*.5f>MV_H)return 6;
        }
        for(int f=0;f<frames;f++){
            solo.at=frames==1?solo.cue[n-1].end*.36:1000.*f/60.;
            if(frames==1){
                // Compare the opening pet with a pet-free frame. Without a pet,
                // compare visible glyphs against the exact same animated sky.
                unsigned char *mask=playing.masks+3*WORD_SIZE;
                if(no_pet)memset(mask,0,WORD_SIZE);
                else {solo.at=55;pet_ready=0;}
                mv_draw(&buf,0,4.,0);
                if(no_pet)memcpy(mask,data+2*WORD_SIZE,WORD_SIZE);
                else pet_ready=1;
                uint32_t *comparison=malloc(MV_PX*4);
                if(!comparison)return 10;
                for(int j=0;j<MV_H;j++)memcpy(comparison+j*MV_W,mv_line(&buf,j),MV_W*4);
                mv_draw(&buf,1,4.,0);
                int changed=0;
                for(int j=0;j<MV_H;j++){
                    uint32_t *row=mv_line(&buf,j);
                    for(int x=0;x<MV_W;x++)changed+=(comparison[j*MV_W+x]!=row[x]);
                }
                free(comparison);
                if(changed<80){
                    fprintf(stderr,"%s, id=%d\n",no_pet?"no visible lyrics":"no pet on opening",id);
                    return 11;
                }
                solo.at=solo.cue[n-1].end*.36;
            }
            buf.map=sides[f&1];
            mv_draw(&buf,f&1,4.,0);
            fx.drawn[f&1]=1;
            for(int y=0;y<MV_H;y++){
                uint32_t *p=mv_line(&buf,y);
                if(p[-1]||p[MV_W])return 7;
                if(!getenv("CHECK_ONLY")){
                    unsigned char line[MV_W*3];
                    for(int x=0;x<MV_W;x++){
                        unsigned q=p[x],a=255-(q>>24);
                        line[x*3]=((q>>16)&255)+(11+y/110)*a/255;
                        line[x*3+1]=((q>>8)&255)+(24+x/53)*a/255;
                        line[x*3+2]=(q&255)+(49+x/42)*a/255;
                    }
                    if(fwrite(line,1,sizeof line,stdout)!=sizeof line)return 8;
                }
            }
        }
        count++;
    }
    fprintf(stderr,"MV %d compositions, %d frames\n",count,count*frames);
    return !count;
}

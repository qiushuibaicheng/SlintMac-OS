#ifndef SLINT_OS_RKDECODE_H
#define SLINT_OS_RKDECODE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct RkStream RkStream;

struct RkFrame {
    int fd, width, height;
    uint32_t pitches[2], offsets[2];
};

/* One caller per stream. Only the built-in root-owned MP4 is accepted. */
RkStream *rk_open(const char *path);

/* 0 = linear NV12, -1 = failure. The fd is borrowed, never close it.
 * Its backing AVFrame stays alive for the following two rk_next calls.
 * The caller supplies the playback clock and must retire scanout before close. */
int rk_next(RkStream *s, struct RkFrame *out);
void rk_rate(RkStream *s, uint32_t *num, uint32_t *den);
void rk_close(RkStream *s);

#ifdef __cplusplus
}
#endif
#endif

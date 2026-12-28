#ifndef SLINT_OS_RKSOUND_H
#define SLINT_OS_RKSOUND_H

#include <stdint.h>
#include <libavformat/avformat.h>

typedef struct RkSound RkSound;

/* Single-threaded AAC playback. The caller owns all streams and packets. */
RkSound *sound_open(const AVStream *stream, int volume);
int sound_activate(RkSound *s,RkSound *old);
void sound_pause(RkSound *s,int pause);
/* Pass NULL once at demux EOF to submit the tail. Negative = playback failure. */
int sound_packet(RkSound *s, const AVPacket *pkt);
/* Audible absolute stream PTS in microseconds, or AV_NOPTS_VALUE while priming. */
int sound_wants_packet(RkSound *s);
int64_t sound_clock(RkSound *s);
/* Drop queued audio immediately. Close after the last displayed frame. */
void sound_close(RkSound *s);

#endif

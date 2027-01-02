/* Local ARM64 protocol, one decoder per connected AF_UNIX SOCK_SEQPACKET.
 * Numeric data and parsed access units only. No filenames, URLs or commands. */
#ifndef SLINT_CODEC_IPC_H
#define SLINT_CODEC_IPC_H
#include <stdint.h>

#define SLINT_CODEC_MAGIC UINT32_C(0x534d5031)
#define SLINT_CODEC_SOCKET_ENV "SLINT_MPP_SOCKET"
enum {
    SC_OPEN=1, SC_AU, SC_PULL, SC_EOS, SC_FLUSH, SC_RELEASE, SC_PRESENT,
    SC_OK=16, SC_FRAME, SC_ERROR
};
enum {
    SC_KEY=1, SC_REQUESTED=2, SC_VISIBLE=4, SC_H264=264, SC_H265=265,
    SC_INLINE=32768, SC_MAX_EXTRA=1024*1024, SC_MAX_AU=12*1024*1024,
    SC_MAX_FRAME=32*1024*1024, SC_MAX_LEASES=8, SC_MAX_PENDING=48,
    SC_MAX_CATCHUP=12
};
typedef struct {
    uint32_t magic, op, size, flags;
    uint32_t codec, width, height, lease;
    int64_t pts;
    uint32_t offset[2], stride[2];
} SlintCodecMsg;
_Static_assert(sizeof(SlintCodecMsg)==56,"Slint codec wire header");

/* All unused fields zero. Header and any inline bytes form ONE datagram.
 * OPEN: codec=264 or 265, width, height, size=codec_data length (can be 0).
 * AU: size>0, flags=SC_KEY or 0, pts=opaque positive microsecond tag.
 * OPEN/AU payload: size<=SC_INLINE means exactly size inline bytes, no fd.
 * Larger: header only + one SCM_RIGHTS memfd of exactly size bytes, sealed
 * against write, shrink, grow and seal changes. Reject truncation/extra fds.
 * PULL, EOS, FLUSH: header only. RELEASE: lease only, NO reply. It may
 * arrive while awaiting PULL. Keep active leases across FLUSH and EOS.
 *
 * One reply per request except RELEASE. OPEN/FLUSH => OK. AU/EOS => OK
 * or FRAME. After every FRAME, PULL until OK (EAGAIN, or fully drained EOS).
 * ERROR or disconnect ends the session. FRAME: positive lease, pts, visible
 * width/height, size=object bytes, linear NV12 offsets (including crop) and
 * byte strides, plus exactly one DMA-BUF fd. Retain frame to RELEASE/EOF.
 * FRAME flags REQUESTED / VISIBLE signal the local TV overlay state.
 * PRESENT: optional before RELEASE, lease + monotonic presentation time
 * in microseconds, flags = late frames skipped at handoff (0..SC_MAX_CATCHUP).
 * No fd and no reply. Geometry always comes from MPP.
 */
#endif

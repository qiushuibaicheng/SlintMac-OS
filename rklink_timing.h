/* LinkPad only. Durations and monotonic timestamps below are microseconds. */
#pragma once
#include <stdint.h>

static inline int rklink_latency_valid(int64_t ms)
{
    return ms >= 12 && ms <= 84;
}

/* Detect a broken H.264 prediction chain only while new RTP data keeps
 * arriving. Static desktops and network outages must not trigger a refresh. */
struct rklink_repair {
    uint32_t packets, pictures;
    int64_t last_picture, last_request;
};

static inline int rklink_request_picture(struct rklink_repair *r, int64_t now,
                                          uint32_t packets, uint32_t pictures)
{
    int active = packets != r->packets;
    if (!pictures || pictures != r->pictures || !active || now < r->last_picture)
        r->last_picture = now;
    r->packets = packets;
    r->pictures = pictures;
    if (!active || now-r->last_picture < 250000 ||
        (r->last_request && now-r->last_request < 2000000))
        return 0;
    r->last_request = now;
    return 1;
}

/* On this 60 Hz panel an early atomic commit latches a picture even if
 * several more pictures decode before the same vblank. During a known
 * burst, give MPP a small chance to supersede a stale decoded picture.
 * Leave >7 ms for scanout submission and never wait for ordinary frames.
 * Use a fixed deadline so incoming work cannot prolong the wait. */
static inline int64_t rklink_burst_deadline(int64_t last, int64_t now,
                                           int64_t picture, int64_t newest)
{
    if (last <= 0 || now < last || now - last >= 9000 ||
        picture <= 0 || newest <= picture || newest > now)
        return 0;
    int64_t left = 9000 - (now - last);
    return now + (left < 3000 ? left : 3000);
}

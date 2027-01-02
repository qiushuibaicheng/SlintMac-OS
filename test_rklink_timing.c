/* Standalone. No GStreamer, hardware, sockets or active desktop required. */
#include <assert.h>
#include "rklink_timing.h"

int main(void)
{
    assert(!rklink_latency_valid(11) && rklink_latency_valid(12));
    assert(rklink_latency_valid(42) && rklink_latency_valid(84));
    assert(!rklink_latency_valid(85) && !rklink_latency_valid(INT64_MAX));
    /* First picture, ordinary packet, stale clock, no PTS, close to vblank. */
    assert(!rklink_burst_deadline(0, 2000, 1000, 1500));
    assert(!rklink_burst_deadline(1000, 2000, 1500, 1499));
    assert(!rklink_burst_deadline(1000, 2000, 1500, 2200));
    assert(!rklink_burst_deadline(1000, 2000, 0, 1800));
    assert(!rklink_burst_deadline(1000, 10000, 1500, 2000));
    assert(!rklink_burst_deadline(1000, 17800, 1500, 2000));
    /* A newer AU is already being decoded in this refresh interval. */
    assert(rklink_burst_deadline(1000, 3000, 1300, 1700) == 6000);
    assert(rklink_burst_deadline(1000, 9400, 5300, 8100) == 10000);
    struct rklink_repair r = {0};
    assert(!rklink_request_picture(&r, 5000000, 50, 15));
    assert(!rklink_request_picture(&r, 6000000, 50, 15));
    assert(!rklink_request_picture(&r, 6125000, 70, 15));
    assert(rklink_request_picture(&r, 6250000, 80, 15));
    assert(!rklink_request_picture(&r, 6500000, 110, 15));
    assert(!rklink_request_picture(&r, 8250000, 112, 16));
    assert(!rklink_request_picture(&r, 8500000, 112, 16));
    assert(!rklink_request_picture(&r, 8625000, 140, 16));
    assert(rklink_request_picture(&r, 8750000, 170, 16));
    return 0;
}

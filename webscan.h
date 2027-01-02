#ifndef SLINT_WEBSCAN_H
#define SLINT_WEBSCAN_H
#include "webplane.h"

/* Only the low-privilege listener owns KMS. The outside connection never
 * provides a DMA-BUF. Its decoder child sends only its own validated frames. */
enum { SC_NORMAL_STREAMS=2, SC_TV_STREAMS=SC_NORMAL_STREAMS+1 };
int webscan_open(void);
int webscan_wait(int channels[SC_TV_STREAMS]);
void webscan_detach(void);
int webscan_requested(void);
void webscan_close(void);
#endif

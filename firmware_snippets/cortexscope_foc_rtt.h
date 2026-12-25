/**
 * CortexScope Studio v2 — Low-overhead STM32 FOC High-Speed Telemetry Header
 *
 * Protocols:
 *   1) JustFloat (default, VOFA+ compatible): float32[N] + tail {0x00, 0x00, 0x80, 0x7F}
 *   2) cortex_seq (optional, exact drop detection):
 *        0xAA 0x55 <uint8 ch_count> <uint32 seq_le> <float32[N]>
 *
 * Transport:
 *   - SEGGER RTT over DAPLink + OpenOCD on dedicated Up Channel 1 (keeps Ch0 for text logs!).
 *   - Configured explicitly with SEGGER_RTT_MODE_NO_BLOCK_SKIP so a 20 kHz ISR (50 us budget)
 *     never blocks and never writes partial frames.
 *   - NOTE for STM32F7 / STM32H7 with D-Cache enabled:
 *     Place `_SEGGER_RTT` and `cortexscope_rtt_up_buf` in a non-cacheable MPU region / DTCM!
 *
 * Usage:
 *   1) During init:
 *        cortexscope_rtt_init();
 *   2) In your 10kHz/20kHz FOC current-loop ISR (or downsampled task):
 *        cortexscope_foc_send(ia, ib, ic, id, iq, theta_e, ta, tb);
 */

#ifndef CORTEXSCOPE_FOC_RTT_H
#define CORTEXSCOPE_FOC_RTT_H

#include <stdint.h>
#include <string.h>

#ifndef CORTEXSCOPE_CH_COUNT
#define CORTEXSCOPE_CH_COUNT 8
#endif

#ifndef CORTEXSCOPE_RTT_CHANNEL
#define CORTEXSCOPE_RTT_CHANNEL 1
#endif

#ifndef CORTEXSCOPE_RTT_BUF_SIZE
#define CORTEXSCOPE_RTT_BUF_SIZE 4096
#endif

typedef struct __attribute__((packed)) {
    float    ch[CORTEXSCOPE_CH_COUNT];
    uint8_t  tail[4];  /* 0x00, 0x00, 0x80, 0x7F (IEEE-754 +Inf) */
} CortexScope_JustFloatFrame_t;

typedef struct __attribute__((packed)) {
    uint8_t  sync0;    /* 0xAA */
    uint8_t  sync1;    /* 0x55 */
    uint8_t  count;    /* CORTEXSCOPE_CH_COUNT */
    uint32_t seq;      /* monotonic sample sequence counter */
    float    ch[CORTEXSCOPE_CH_COUNT];
} CortexScope_SeqFrame_t;

#ifdef USE_SEGGER_RTT
#include "SEGGER_RTT.h"

static uint8_t cortexscope_rtt_up_buf[CORTEXSCOPE_RTT_BUF_SIZE];
static volatile uint32_t cortexscope_rtt_sent_cnt = 0;
static volatile uint32_t cortexscope_rtt_drop_cnt = 0;
static volatile uint32_t cortexscope_rtt_seq = 0;

static inline void cortexscope_rtt_init(void) {
    SEGGER_RTT_ConfigUpBuffer(
        CORTEXSCOPE_RTT_CHANNEL,
        "CortexScope",
        cortexscope_rtt_up_buf,
        sizeof(cortexscope_rtt_up_buf),
        SEGGER_RTT_MODE_NO_BLOCK_SKIP
    );
}

static inline void cortexscope_send_frame(const float values[CORTEXSCOPE_CH_COUNT]) {
    CortexScope_JustFloatFrame_t frame;
    memcpy(frame.ch, values, sizeof(frame.ch));
    frame.tail[0] = 0x00;
    frame.tail[1] = 0x00;
    frame.tail[2] = 0x80;
    frame.tail[3] = 0x7F;
    unsigned written = SEGGER_RTT_WriteNoLock(CORTEXSCOPE_RTT_CHANNEL, &frame, sizeof(frame));
    if (written == sizeof(frame)) {
        cortexscope_rtt_sent_cnt++;
    } else {
        cortexscope_rtt_drop_cnt++;
    }
}

static inline void cortexscope_send_seq_frame(const float values[CORTEXSCOPE_CH_COUNT]) {
    CortexScope_SeqFrame_t frame;
    frame.sync0 = 0xAA;
    frame.sync1 = 0x55;
    frame.count = (uint8_t)CORTEXSCOPE_CH_COUNT;
    frame.seq = cortexscope_rtt_seq++;
    memcpy(frame.ch, values, sizeof(frame.ch));
    unsigned written = SEGGER_RTT_WriteNoLock(CORTEXSCOPE_RTT_CHANNEL, &frame, sizeof(frame));
    if (written == sizeof(frame)) {
        cortexscope_rtt_sent_cnt++;
    } else {
        cortexscope_rtt_drop_cnt++;
    }
}

#if CORTEXSCOPE_CH_COUNT == 8
static inline void cortexscope_foc_send(
    float ia, float ib, float ic,
    float id, float iq, float theta_e,
    float ta, float tb
) {
    const float vals[8] = { ia, ib, ic, id, iq, theta_e, ta, tb };
    cortexscope_send_frame(vals);
}
#endif

#endif /* USE_SEGGER_RTT */

#endif /* CORTEXSCOPE_FOC_RTT_H */

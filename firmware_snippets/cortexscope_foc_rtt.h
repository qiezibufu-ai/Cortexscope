/* SPDX-License-Identifier: MIT */
/**
 * CortexScope Studio — Low-overhead STM32 FOC High-Speed Telemetry Header
 *
 * Protocols:
 *   1) JustFloat (default, VOFA+ compatible): float32[N] + tail {0x00, 0x00, 0x80, 0x7F}
 *   2) cortex_seq (optional, exact drop detection):
 *        0xAA 0x55 <uint8 ch_count> <uint32 seq_le> <float32[N]>
 *
 * Presets & Bandwidth Budget (Horco CMSIS-DAP v2 USB-FS @ 12 MHz SWD = 560.2 KB/s sustained):
 *   - Default preset (4CH @ 20 kHz JustFloat):  20 B/frame * 20,000 Hz = 400 KB/s  (0 drop verified!)
 *   - Full FOC preset (8CH @ 10 kHz JustFloat): 36 B/frame * 10,000 Hz = 360 KB/s
 *     (Define `#define CORTEXSCOPE_PRESET_8CH_10KHZ` before including this header.)
 *   - NOTE: 8CH @ 20 kHz JustFloat requires 720 KB/s, exceeding 64B USB-FS CMSIS-DAP bandwidth.
 *
 * Transport:
 *   - SEGGER RTT on dedicated Up Channel 1 (keeps Ch0 for text logs!).
 *   - Configured explicitly with SEGGER_RTT_MODE_NO_BLOCK_SKIP so a 20 kHz ISR (50 us budget)
 *     never blocks and never writes partial frames. Monitor `cortexscope_rtt_drop_cnt` in Watch!
 *   - Default ring buffer is 16384 bytes (~40 ms headroom at 400 KB/s).
 *   - NOTE for STM32F7 / STM32H7 with D-Cache enabled:
 *     Place `_SEGGER_RTT` and `cortexscope_rtt_up_buf` in a non-cacheable MPU region / DTCM!
 *
 * Quickstart (4CH @ 20 kHz — drop `SEGGER_RTT.h`, `SEGGER_RTT.c` and this header
 * from `firmware_snippets/` into your Cortex-M project; all MIT-licensed):
 *   #define USE_SEGGER_RTT
 *   #include "cortexscope_foc_rtt.h"
 *
 *   // Init once after system clocks:
 *   SEGGER_RTT_Init();
 *   cortexscope_rtt_init();
 *
 *   // In your 20 kHz current-loop ISR:
 *   cortexscope_foc_send4(ia, ib, ic, theta_e);
 */

#ifndef CORTEXSCOPE_FOC_RTT_H
#define CORTEXSCOPE_FOC_RTT_H

#include <stdint.h>
#include <string.h>

#ifdef CORTEXSCOPE_PRESET_8CH_10KHZ
#ifndef CORTEXSCOPE_CH_COUNT
#define CORTEXSCOPE_CH_COUNT 8
#endif
#endif

#ifndef CORTEXSCOPE_CH_COUNT
#define CORTEXSCOPE_CH_COUNT 4
#endif

#ifndef CORTEXSCOPE_RTT_CHANNEL
#define CORTEXSCOPE_RTT_CHANNEL 1
#endif

#ifndef CORTEXSCOPE_RTT_BUF_SIZE
#define CORTEXSCOPE_RTT_BUF_SIZE 16384
#endif

#ifndef CORTEXSCOPE_RTT_NAME
#if CORTEXSCOPE_CH_COUNT == 4
#define CORTEXSCOPE_RTT_NAME "ia,ib,ic,theta_e"
#elif CORTEXSCOPE_CH_COUNT == 8
#define CORTEXSCOPE_RTT_NAME "ia,ib,ic,id,iq,theta_e,ta,tb"
#else
#define CORTEXSCOPE_RTT_NAME "CortexScope"
#endif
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
        CORTEXSCOPE_RTT_NAME,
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

#if CORTEXSCOPE_CH_COUNT == 4
static inline void cortexscope_foc_send4(float ia, float ib, float ic, float theta_e) {
    const float vals[4] = { ia, ib, ic, theta_e };
    cortexscope_send_frame(vals);
}
#endif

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

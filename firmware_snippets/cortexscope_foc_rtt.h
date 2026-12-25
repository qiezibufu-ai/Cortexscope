/**
 * CortexScope Studio v2 — Zero-overhead STM32 FOC High-Speed Telemetry Header
 *
 * Protocol: VOFA+ JustFloat (float32[N] + tail {0x00, 0x00, 0x80, 0x7F})
 * Transport:
 *   1) SEGGER RTT over DAPLink + OpenOCD (preferred, up to 10-20 kHz, no UART pins needed):
 *        SEGGER_RTT_WriteNoLock(0, &pkt, sizeof(pkt));
 *   2) UART / USB-CDC DMA (921600+ baud):
 *        HAL_UART_Transmit_DMA(&huart1, (uint8_t*)&pkt, sizeof(pkt));
 *
 * Example in your 10kHz/20kHz FOC current-loop ISR:
 *   cortexscope_foc_send(ia, ib, ic, id, iq, theta_e, ta, tb);
 */

#ifndef CORTEXSCOPE_FOC_RTT_H
#define CORTEXSCOPE_FOC_RTT_H

#include <stdint.h>
#include <string.h>

#ifndef CORTEXSCOPE_CH_COUNT
#define CORTEXSCOPE_CH_COUNT 8
#endif

typedef struct __attribute__((packed)) {
    float    ch[CORTEXSCOPE_CH_COUNT];
    uint8_t  tail[4];  /* 0x00, 0x00, 0x80, 0x7F (IEEE-754 +Inf) */
} CortexScope_JustFloatFrame_t;

#ifdef USE_SEGGER_RTT
#include "SEGGER_RTT.h"

static inline void cortexscope_send_frame(const float values[CORTEXSCOPE_CH_COUNT]) {
    CortexScope_JustFloatFrame_t frame;
    memcpy(frame.ch, values, sizeof(frame.ch));
    frame.tail[0] = 0x00;
    frame.tail[1] = 0x00;
    frame.tail[2] = 0x80;
    frame.tail[3] = 0x7F;
    SEGGER_RTT_WriteNoLock(0, &frame, sizeof(frame));
}

static inline void cortexscope_foc_send(
    float ia, float ib, float ic,
    float id, float iq, float theta_e,
    float ta, float tb
) {
    const float vals[8] = { ia, ib, ic, id, iq, theta_e, ta, tb };
    cortexscope_send_frame(vals);
}
#endif /* USE_SEGGER_RTT */

#endif /* CORTEXSCOPE_FOC_RTT_H */

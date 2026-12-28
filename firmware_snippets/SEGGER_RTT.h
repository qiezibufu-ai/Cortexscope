/* SPDX-License-Identifier: MIT */
/**
 * Copyright (c) 2026 CrowieHuang <qiezibufu@gmail.com>
 *
 * Clean-room MIT-licensed minimal SEGGER RTT compatible ring-buffer library
 * for CortexScope Studio (and any standard RTT host tool).
 *
 * Features:
 *   - Binary-compatible `_SEGGER_RTT` control block layout (acID="SEGGER RTT")
 *   - Zero external MCU vendor header dependency (no `#include "main.h"`)
 *   - Up Channel 0 ("Terminal") + Up Channel 1 (high-speed waveform stream)
 *   - Down Channel 0 ("Terminal") host -> MCU receive ring buffer
 *   - Non-blocking ISR-safe write (`SEGGER_RTT_MODE_NO_BLOCK_SKIP` / `TRIM`)
 *   - Portable Cortex-M DMB barrier across GCC, Clang, ArmCC/ArmClang, and IAR
 */

#ifndef SEGGER_RTT_H
#define SEGGER_RTT_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#ifndef SEGGER_RTT_MAX_NUM_UP_BUFFERS
#define SEGGER_RTT_MAX_NUM_UP_BUFFERS    2
#endif

#ifndef SEGGER_RTT_MAX_NUM_DOWN_BUFFERS
#define SEGGER_RTT_MAX_NUM_DOWN_BUFFERS  1
#endif

#ifndef RTT_UP0_BUF_SIZE
#define RTT_UP0_BUF_SIZE                 512U
#endif

#ifndef RTT_DOWN0_BUF_SIZE
#define RTT_DOWN0_BUF_SIZE               64U
#endif

#define SEGGER_RTT_MODE_NO_BLOCK_SKIP    0U
#define SEGGER_RTT_MODE_NO_BLOCK_TRIM    1U

typedef struct {
    const char*       sName;
    char*             pBuffer;
    unsigned          SizeOfBuffer;
    volatile unsigned WrOff;
    volatile unsigned RdOff;
    unsigned          Flags;
} SEGGER_RTT_BUFFER_UP;

typedef struct {
    const char*       sName;
    char*             pBuffer;
    unsigned          SizeOfBuffer;
    volatile unsigned WrOff;
    volatile unsigned RdOff;
    unsigned          Flags;
} SEGGER_RTT_BUFFER_DOWN;

typedef struct {
    char                   acID[16];
    int                    MaxNumUpBuffers;
    int                    MaxNumDownBuffers;
    SEGGER_RTT_BUFFER_UP   aUp[SEGGER_RTT_MAX_NUM_UP_BUFFERS];
    SEGGER_RTT_BUFFER_DOWN aDown[SEGGER_RTT_MAX_NUM_DOWN_BUFFERS];
} SEGGER_RTT_CB;

extern SEGGER_RTT_CB _SEGGER_RTT;

void     SEGGER_RTT_Init(void);
int      SEGGER_RTT_ConfigUpBuffer(unsigned BufferIndex, const char* sName, void* pBuffer, unsigned BufferSize, unsigned Flags);
int      SEGGER_RTT_ConfigDownBuffer(unsigned BufferIndex, const char* sName, void* pBuffer, unsigned BufferSize, unsigned Flags);
unsigned SEGGER_RTT_WriteNoLock(unsigned BufferIndex, const void* pBuffer, unsigned NumBytes);
unsigned SEGGER_RTT_Write(unsigned BufferIndex, const void* pBuffer, unsigned NumBytes);
unsigned SEGGER_RTT_WriteString(unsigned BufferIndex, const char* s);
unsigned SEGGER_RTT_Read(unsigned BufferIndex, void* pBuffer, unsigned BufferSize);
int      SEGGER_RTT_HasData(unsigned BufferIndex);

#ifdef __cplusplus
}
#endif

#endif /* SEGGER_RTT_H */

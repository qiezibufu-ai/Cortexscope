/* SPDX-License-Identifier: MIT */
/**
 * Copyright (c) 2026 CrowieHuang <qiezibufu@gmail.com>
 *
 * Clean-room MIT-licensed minimal SEGGER RTT compatible ring-buffer library
 * for CortexScope Studio. Drop `SEGGER_RTT.h` and `SEGGER_RTT.c` directly into
 * Keil MDK, STM32CubeIDE, CMake/GCC, or PlatformIO Cortex-M projects.
 *
 * NOTE for Cortex-M7 (STM32F7 / STM32H7) with D-Cache enabled:
 *   Place `_SEGGER_RTT` and your waveform ring buffer in DTCM or a
 *   non-cacheable MPU region so SWD DMA reads always observe fresh data.
 */

#include "SEGGER_RTT.h"
#include <string.h>

/* Portable Data Memory Barrier for ARM Cortex-M (GCC/Clang, ArmCC, IAR). */
#if defined(__arm__) || defined(__thumb__) || defined(__ARM_ARCH)
  #if defined(__CC_ARM)
    #define _RTT_DMB() __dmb(0xF)
  #elif defined(__ICCARM__)
    #include <intrinsics.h>
    #define _RTT_DMB() __DMB()
  #elif defined(__GNUC__) || defined(__clang__)
    #define _RTT_DMB() __asm volatile("dmb" ::: "memory")
  #else
    #define _RTT_DMB() ((void)0)
  #endif
#else
  /* Host unit-test / simulation fallback */
  #define _RTT_DMB() ((void)0)
#endif

SEGGER_RTT_CB _SEGGER_RTT;

static char _acUpBuffer0[RTT_UP0_BUF_SIZE];
static char _acDownBuffer0[RTT_DOWN0_BUF_SIZE];

static void _rtt_init_id(void)
{
    volatile char* pID = _SEGGER_RTT.acID;
    static const char sId[16] = "SEGGER RTT";
    int i;
    /* Write magic in reverse order so a polling probe never sees a partial ID. */
    for (i = 15; i >= 0; i--) {
        pID[i] = sId[i];
    }
    _RTT_DMB();
}

void SEGGER_RTT_Init(void)
{
    memset(&_SEGGER_RTT, 0, sizeof(_SEGGER_RTT));
    _SEGGER_RTT.MaxNumUpBuffers   = SEGGER_RTT_MAX_NUM_UP_BUFFERS;
    _SEGGER_RTT.MaxNumDownBuffers = SEGGER_RTT_MAX_NUM_DOWN_BUFFERS;

    _SEGGER_RTT.aUp[0].sName        = "Terminal";
    _SEGGER_RTT.aUp[0].pBuffer      = _acUpBuffer0;
    _SEGGER_RTT.aUp[0].SizeOfBuffer = RTT_UP0_BUF_SIZE;
    _SEGGER_RTT.aUp[0].WrOff        = 0U;
    _SEGGER_RTT.aUp[0].RdOff        = 0U;
    _SEGGER_RTT.aUp[0].Flags        = SEGGER_RTT_MODE_NO_BLOCK_SKIP;

    _SEGGER_RTT.aDown[0].sName        = "Terminal";
    _SEGGER_RTT.aDown[0].pBuffer      = _acDownBuffer0;
    _SEGGER_RTT.aDown[0].SizeOfBuffer = RTT_DOWN0_BUF_SIZE;
    _SEGGER_RTT.aDown[0].WrOff        = 0U;
    _SEGGER_RTT.aDown[0].RdOff        = 0U;
    _SEGGER_RTT.aDown[0].Flags        = SEGGER_RTT_MODE_NO_BLOCK_SKIP;

    _RTT_DMB();
    _rtt_init_id();
}

int SEGGER_RTT_ConfigUpBuffer(unsigned BufferIndex, const char* sName, void* pBuffer, unsigned BufferSize, unsigned Flags)
{
    SEGGER_RTT_BUFFER_UP* pRing;
    if (BufferIndex >= (unsigned)SEGGER_RTT_MAX_NUM_UP_BUFFERS) {
        return -1;
    }
    if (pBuffer == NULL || BufferSize < 2U) {
        return -1;
    }
    pRing = &_SEGGER_RTT.aUp[BufferIndex];
    pRing->sName        = sName;
    pRing->pBuffer      = (char*)pBuffer;
    pRing->SizeOfBuffer = BufferSize;
    pRing->WrOff        = 0U;
    pRing->RdOff        = 0U;
    pRing->Flags        = Flags;
    _RTT_DMB();
    return 0;
}

int SEGGER_RTT_ConfigDownBuffer(unsigned BufferIndex, const char* sName, void* pBuffer, unsigned BufferSize, unsigned Flags)
{
    SEGGER_RTT_BUFFER_DOWN* pRing;
    if (BufferIndex >= (unsigned)SEGGER_RTT_MAX_NUM_DOWN_BUFFERS) {
        return -1;
    }
    if (pBuffer == NULL || BufferSize < 2U) {
        return -1;
    }
    pRing = &_SEGGER_RTT.aDown[BufferIndex];
    pRing->sName        = sName;
    pRing->pBuffer      = (char*)pBuffer;
    pRing->SizeOfBuffer = BufferSize;
    pRing->WrOff        = 0U;
    pRing->RdOff        = 0U;
    pRing->Flags        = Flags;
    _RTT_DMB();
    return 0;
}

unsigned SEGGER_RTT_WriteNoLock(unsigned BufferIndex, const void* pBuffer, unsigned NumBytes)
{
    SEGGER_RTT_BUFFER_UP* pRing;
    unsigned wr;
    unsigned rd;
    unsigned size;
    unsigned avail;
    unsigned firstPart;
    const char* pData = (const char*)pBuffer;

    if (BufferIndex >= (unsigned)SEGGER_RTT_MAX_NUM_UP_BUFFERS || pBuffer == NULL || NumBytes == 0U) {
        return 0U;
    }
    pRing = &_SEGGER_RTT.aUp[BufferIndex];
    size  = pRing->SizeOfBuffer;
    if (pRing->pBuffer == NULL || size < 2U) {
        return 0U;
    }

    wr = pRing->WrOff;
    rd = pRing->RdOff;
    if (wr >= size || rd >= size) {
        return 0U;
    }
    avail = (rd <= wr) ? (size - 1U - wr + rd) : (rd - wr - 1U);

    if (NumBytes > avail) {
        if ((pRing->Flags & 3U) == SEGGER_RTT_MODE_NO_BLOCK_TRIM) {
            NumBytes = avail;
        } else {
            return 0U;
        }
    }
    if (NumBytes == 0U) {
        return 0U;
    }

    firstPart = size - wr;
    if (firstPart >= NumBytes) {
        memcpy(pRing->pBuffer + wr, pData, NumBytes);
        wr += NumBytes;
        if (wr == size) {
            wr = 0U;
        }
    } else {
        memcpy(pRing->pBuffer + wr, pData, firstPart);
        memcpy(pRing->pBuffer, pData + firstPart, NumBytes - firstPart);
        wr = NumBytes - firstPart;
    }

    _RTT_DMB();
    pRing->WrOff = wr;
    return NumBytes;
}

unsigned SEGGER_RTT_Write(unsigned BufferIndex, const void* pBuffer, unsigned NumBytes)
{
    return SEGGER_RTT_WriteNoLock(BufferIndex, pBuffer, NumBytes);
}

unsigned SEGGER_RTT_WriteString(unsigned BufferIndex, const char* s)
{
    if (s == NULL) {
        return 0U;
    }
    return SEGGER_RTT_WriteNoLock(BufferIndex, s, (unsigned)strlen(s));
}

int SEGGER_RTT_HasData(unsigned BufferIndex)
{
    const SEGGER_RTT_BUFFER_DOWN* pRing;
    if (BufferIndex >= (unsigned)SEGGER_RTT_MAX_NUM_DOWN_BUFFERS) {
        return 0;
    }
    pRing = &_SEGGER_RTT.aDown[BufferIndex];
    if (pRing->pBuffer == NULL || pRing->SizeOfBuffer < 2U) {
        return 0;
    }
    return (pRing->WrOff != pRing->RdOff) ? 1 : 0;
}

unsigned SEGGER_RTT_Read(unsigned BufferIndex, void* pBuffer, unsigned BufferSize)
{
    SEGGER_RTT_BUFFER_DOWN* pRing;
    unsigned wr;
    unsigned rd;
    unsigned size;
    unsigned avail;
    unsigned toRead;
    unsigned firstPart;
    char* pOut = (char*)pBuffer;

    if (BufferIndex >= (unsigned)SEGGER_RTT_MAX_NUM_DOWN_BUFFERS || pBuffer == NULL || BufferSize == 0U) {
        return 0U;
    }
    pRing = &_SEGGER_RTT.aDown[BufferIndex];
    size  = pRing->SizeOfBuffer;
    if (pRing->pBuffer == NULL || size < 2U) {
        return 0U;
    }

    wr = pRing->WrOff;
    rd = pRing->RdOff;
    if (wr >= size || rd >= size || wr == rd) {
        return 0U;
    }
    avail = (rd < wr) ? (wr - rd) : (size - rd + wr);
    toRead = (avail < BufferSize) ? avail : BufferSize;

    firstPart = size - rd;
    if (firstPart >= toRead) {
        memcpy(pOut, pRing->pBuffer + rd, toRead);
        rd += toRead;
        if (rd == size) {
            rd = 0U;
        }
    } else {
        memcpy(pOut, pRing->pBuffer + rd, firstPart);
        memcpy(pOut + firstPart, pRing->pBuffer, toRead - firstPart);
        rd = toRead - firstPart;
    }

    _RTT_DMB();
    pRing->RdOff = rd;
    return toRead;
}

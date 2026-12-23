// SPDX-License-Identifier: GPL-2.0-or-later
/* Fault-inject the board's ECC routine without touching real registers. */
#include <assert.h>
#include <errno.h>
#include <stdint.h>

typedef uint32_t u32;
#define SZ_1M (1U << 20)
#define BIT(x) (1U << (x))
#define min(a, b) ((a) < (b) ? (a) : (b))
#define SDRAM_UNLOCK_KEY 0xfc600309U
#define SDRAM_CONF_ECC_EN BIT(7)
#define SDRAM_CONF_CACHE_ADDR_CTRL BIT(11)
#define SDRAM_ICR_RESET_ALL BIT(31)
#define SDRAM_TEST_DONE BIT(12)
#define SDRAM_TEST_FAIL BIT(13)
#define ASPEED_SDRAM_CTRL (&controller)
#define puts(s) ((void)(s))

static struct ast2500_sdrammc_regs {
    u32 protection_key, config, intr_ctrl, ecc_range_ctrl;
    u32 ecc_test_ctrl, test_addr, test_init_val;
} controller;
static struct global_data { u32 ram_size; } _gd, *gd = &_gd;
static u32 capacity, aperture, writes, polled;
static enum { OK, BAD_CONFIG, BAD_RANGE, TIMEOUT, TEST_FAIL, NO_SCRUB } fault;

static u32 ast_sdmc_get_mem_size(void) { return capacity * SZ_1M; }
static u32 ast_sdmc_get_vram_size(void) { return aperture * SZ_1M; }
static u32 readl(u32 *reg) { return *reg; }

static void writel(u32 value, u32 *reg)
{
    writes++;
    if (reg != &controller.protection_key)
        assert(controller.protection_key == SDRAM_UNLOCK_KEY);
    if (fault == BAD_CONFIG && reg == &controller.config)
        return;
    if (fault == BAD_RANGE && reg == &controller.ecc_range_ctrl)
        return;
    if (fault == NO_SCRUB && reg == &controller.ecc_test_ctrl && value == BIT(10))
        return;
    *reg = value;
}

static void setbits_le32(u32 *reg, u32 mask) { writel(*reg | mask, reg); }

static u32 poll(u32 *reg, u32 timeout)
{
    assert(reg == &controller.ecc_test_ctrl && *reg == 0x221);
    assert(controller.test_addr == 0 && controller.test_init_val == 0);
    assert((controller.config & 0x880) == 0x880);
    assert(timeout && timeout <= 5000000);
    polled++;
    if (fault == TIMEOUT)
        return 0;
    return SDRAM_TEST_DONE | (fault == TEST_FAIL ? SDRAM_TEST_FAIL : 0);
}

#define readl_poll_timeout(ptr, status, done, us) \
    ((status) = poll((ptr), (us)), (done) ? 0 : -ETIMEDOUT)

#include "dram.inc"

static void reset(u32 ram, u32 vga)
{
    capacity = ram;
    aperture = vga;
    writes = polled = gd->ram_size = 0;
    fault = OK;
    controller = (struct ast2500_sdrammc_regs){
        .config = 0x431, .test_addr = 1, .test_init_val = 1
    };
}

int main(void)
{
    const u32 vga[] = {8, 16, 32, 64};
    const u32 range[] = {210, 210, 198, 169};
    const u32 usable[] = {210, 210, 199, 170};

    for (u32 i = 0; i < 4; ++i) {
        reset(256, vga[i]);
        assert(dram_init() == 0);
        assert(gd->ram_size == usable[i] * SZ_1M);
        assert(controller.ecc_range_ctrl == range[i] * SZ_1M);
        assert((range[i] + 1) * 9 <= (256 - vga[i]) * 8);
        assert(controller.config == (0x431 | 0x880));
        assert(controller.ecc_test_ctrl == BIT(10) && polled == 1);
        assert(!controller.protection_key && !controller.intr_ctrl);
    }
    for (u32 ram = 128; ram <= 1024; ram *= 2) {
        if (ram == 256)
            continue;
        reset(ram, 64);
        assert(dram_init() == -EINVAL && !gd->ram_size && !writes);
    }
    reset(256, 0);
    assert(dram_init() == -EINVAL && !writes);

    for (int issue = BAD_CONFIG; issue <= NO_SCRUB; ++issue) {
        reset(256, 64);
        fault = issue;
        assert(dram_init() == (issue == TIMEOUT ? -ETIMEDOUT : -EIO));
        assert(!controller.protection_key && !gd->ram_size);
        assert(!controller.ecc_test_ctrl && polled == (issue >= TIMEOUT));
    }
}

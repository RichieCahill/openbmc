// SPDX-License-Identifier: GPL-2.0-only
// Host-only register model for the U-Boot handoff and Linux cooling guard.
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <sys/types.h>
#include <stdint.h>
#include <string.h>

#define BIT(n) (1U << (n))
#define GENMASK(h, l) ((BIT((h) + 1) - 1) & ~(BIT(l) - 1))
#define HZ 100U
#define PWMA 0
#define PWMD 3
#define PWM_MAX 255
#define M_PWM_PERIOD 0x5f
#define M_PWM_DIV_L 5
#define M_PWM_DIV_H 0
#define ASPEED_PTCR_CTRL 0
#define ASPEED_PTCR_CLK_CTRL 4
#define ASPEED_PTCR_DUTY0_CTRL 8
#define ASPEED_PTCR_DUTY1_CTRL 12
#define ASPEED_PTCR_CTRL_SET_PWMA_TYPE_MASK (BIT(12) | BIT(4))
#define ASPEED_PTCR_CTRL_SET_PWMB_TYPE_MASK (BIT(13) | BIT(5))
#define ASPEED_PTCR_CTRL_SET_PWMC_TYPE_MASK (BIT(14) | BIT(6))
#define ASPEED_PTCR_CTRL_SET_PWMD_TYPE_MASK (BIT(15) | BIT(7))
#define ASPEED_PTCR_CTRL_CLK_SRC BIT(1)
#define ASPEED_PTCR_CTRL_CLK_EN BIT(0)
#define ASPEED_PTCR_CLK_CTRL_TYPEM_UNIT 8
#define ASPEED_PTCR_CLK_CTRL_TYPEM_H 4
#define ASPEED_PTCR_CLK_CTRL_TYPEM_MASK 0xffff
#define container_of(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
#define to_delayed_work(w) (w)
#define pr_warn(...) warnings++
#define pr_info(...) recovered++
#define queue_delayed_work(q, w, timeout) (delay = (timeout))
#define clrbits_le32(addr, bits) writel(readl(addr) & ~(bits), addr)
#define setbits_le32(addr, bits) writel(readl(addr) | (bits), addr)
#define clrsetbits_le32(addr, mask, bits) writel((readl(addr) & ~(mask)) | (bits), addr)

struct regmap { uint32_t reg[4]; };
struct work_struct { int dummy; };
struct aspeed_pwm_tacho_data {
    struct regmap *regmap, *scu;
    bool route_fault;
    struct work_struct guard_work;
    bool guarded, unconfirmed;
};

#ifdef HARDWARE
struct device { struct aspeed_pwm_tacho_data *priv; };
struct device_attribute { int unused; };
static struct regmap system_control;
static unsigned int route_errors;
#define dev_get_drvdata(d) ((d)->priv)
#define sysfs_emit sprintf
#define pr_err(...) route_errors++
#endif

static struct regmap pwm;
static uint32_t scu[0x98 / 4];
static uint32_t blocked, read_error, writes, warnings, recovered, delay;
static uint32_t *reg(uint32_t addr)
{
    assert(!(addr & 3));
    if (addr >= 0x1e786000 && addr <= 0x1e78600c)
        return &pwm.reg[(addr - 0x1e786000) / 4];
    assert(addr == 0x1e6e2004 || addr == 0x1e6e2088 || addr == 0x1e6e2090 ||
           addr == 0x1e6e2094);
    return &scu[(addr - 0x1e6e2000) / 4];
}
static uint32_t readl(uint32_t addr) { return *reg(addr); }
static void check_drive(void)
{
    assert(!(readl(0x1e6e2004) & BIT(9)));
    assert(pwm.reg[0] == 0xa5a50f0d && pwm.reg[1] == 0x56785f05);
    assert(!pwm.reg[2] && !pwm.reg[3]);
}
static void writel(uint32_t value, uint32_t addr)
{
    writes++;
    if (addr == 0x1e6e2088)
        check_drive(); // Never connect unverified pads early.
    if (addr != blocked)
        *reg(addr) = value;
}
static int regmap_read(struct regmap *map, uint32_t addr, uint32_t *val)
{
#ifdef HARDWARE
    if (map == &system_control) {
        if (read_error == 0x1e6e2000 + addr)
            return -1;
        *val = readl(0x1e6e2000 + addr);
        return 0;
    }
#endif
    assert(map == &pwm && addr <= 12);
    if (read_error == 0x1e786000 + addr)
        return -1;
    *val = readl(0x1e786000 + addr);
    return 0;
}
static void regmap_write(struct regmap *map, uint32_t addr, uint32_t value)
{
    assert(map == &pwm && addr <= 12);
    writel(value, 0x1e786000 + addr);
}
static void regmap_update_bits(struct regmap *map, uint32_t addr, uint32_t mask, uint32_t val)
{
    uint32_t current;

    if (!regmap_read(map, addr, &current))
        regmap_write(map, addr, (current & ~mask) | (val & mask));
}

#include "early.inc"
#include "guard.inc"

static void init(void)
{
    memset(scu, 0, sizeof(scu));
    *reg(SCU_RESET1) = BIT(9) | BIT(13);
    *reg(SCU_PWM_MUX) = 0xa52100f0;
    pwm = (struct regmap){{0xa5a5ffff, 0x56780000, 0xffffffff, 0x12345678}};
    writes = blocked = warnings = read_error = delay = recovered = 0;
}

#ifdef HARDWARE
static void check_health(struct aspeed_pwm_tacho_data *priv, bool healthy)
{
    struct device dev = {priv};
    char result[4];

    assert(epycd8_pwm_ok_show(&dev, NULL, result) == 2);
    assert(!strcmp(result, healthy ? "1\n" : "0\n"));
}

static void check_routing(struct aspeed_pwm_tacho_data *priv)
{
    static const struct { uint32_t addr, mask; } faults[] = {
        {SCU_PWM_MUX, BIT(0)}, {SCU_PWM_MUX, BIT(1)},
        {SCU_PWM_MUX, BIT(2)}, {SCU_PWM_MUX, BIT(3)},
        {SCU_RESET1, BIT(9)}, {SCU_VPI, BIT(5)},
        {SCU_MODE, BIT(0)}, {SCU_MODE, BIT(1)},
    };

    writes = 0;
    check_health(priv, false); // No SCU.
    priv->scu = &system_control;
    *reg(SCU_VPI) = BIT(4); // VPI off, unrelated field preserved.
    check_health(priv, true);
    for (unsigned i = 0; i < sizeof(faults) / sizeof(*faults); ++i) {
        *reg(faults[i].addr) ^= faults[i].mask;
        check_health(priv, false);
        epycd8_guard_work(&priv->guard_work);
        epycd8_guard_work(&priv->guard_work);
        assert(priv->route_fault && priv->unconfirmed && route_errors == i + 1);
        assert(delay == HZ && !writes);
        *reg(faults[i].addr) ^= faults[i].mask;
        read_error = faults[i].addr;
        check_health(priv, false);
        read_error = 0;
        epycd8_guard_work(&priv->guard_work);
        assert(!priv->route_fault && !priv->unconfirmed && !writes);
        check_health(priv, true);
    }
    for (unsigned i = 0; i < 4; ++i) {
        read_error = PWM_CTRL + 4 * i;
        check_health(priv, false);
        read_error = 0;
        pwm.reg[i] ^= 1;
        check_health(priv, false);
        pwm.reg[i] ^= 1;
    }
    assert(!writes);
    warnings = recovered = 0;
}
#define RETRY HZ
#else
#define RETRY (30 * HZ)
#endif

int main(void)
{
    for (int i = 0; i < 2; i++) {
        init();
        *reg(i ? SCU_MODE : SCU_VPI) = i ? 1 : BIT(5);
        assert(!board_early_init_f() && !writes);
    }
    for (int i = 0; i < 5; i++) {
        init();
        blocked = i == 4 ? SCU_RESET1 : PWM_CTRL + 4 * i;
        assert(!board_early_init_f() && !epycd8_fans_ready());
        assert(readl(SCU_PWM_MUX) == 0xa52100f0);
    }
    init();
    assert(!board_early_init_f() && epycd8_fans_ready());
    check_drive();
    assert(readl(SCU_PWM_MUX) == 0xa52100ff);
    assert(readl(SCU_RESET1) == BIT(13));
    struct aspeed_pwm_tacho_data priv = {.regmap = &pwm, .guarded = true};
#ifdef HARDWARE
    check_routing(&priv);
#endif
    for (int i = 0; i < 4; i++) {
        assert(epycd8_disallowed(&priv, i, 0));
        assert(epycd8_disallowed(&priv, i, 254));
        assert(!epycd8_disallowed(&priv, i, 255));
        writes = 0;
        epycd8_guard_work(&priv.guard_work);
        assert(!writes && !priv.unconfirmed && delay == HZ);
        pwm.reg[i] ^= i == 0 ? 0xfff3 : 0xffff;
        blocked = PWM_CTRL + 4 * i;
        epycd8_guard_work(&priv.guard_work);
        assert(priv.unconfirmed && delay == RETRY && warnings == (unsigned)i + 1);
        epycd8_guard_work(&priv.guard_work);
        assert(priv.unconfirmed && warnings == (unsigned)i + 1);
        blocked = 0;
        epycd8_guard_work(&priv.guard_work);
        assert(!priv.unconfirmed && recovered == (unsigned)i + 1 && delay == HZ);
        check_drive();
    }
    read_error = PWM_CTRL;
    epycd8_guard_work(&priv.guard_work);
    assert(priv.unconfirmed && delay == RETRY);
    assert(!epycd8_disallowed(&priv, 4, 0));
    priv.guarded = false;
    assert(!epycd8_disallowed(&priv, 0, 0));
    return 0;
}

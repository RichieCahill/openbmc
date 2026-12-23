// SPDX-License-Identifier: GPL-2.0-only
// Exercise the production command handler including asynchronous release.
// This model has no GPIO, register, clock or device access.
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>

#define BIT(n) (1u << (n))
#define GENMASK(h, l) ((BIT((h) + 1) - 1) & ~(BIT(l) - 1))
#define HZ 100UL
#define GPIO_LINE_DIRECTION_IN 1
#define GPIO_LINE_DIRECTION_OUT 0
#define guard(type) (void)
#define mutex_lock(lock) ((void)0)
#define mutex_unlock(lock) ((void)0)
#define time_before(a, b) ((long)((a) - (b)) < 0)
#define min_t(type, a, b) ((a) < (b) ? (a) : (b))
#define to_delayed_work(w) (w)
#define container_of(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
#define dev_get_drvdata(d) ((d)->p)
#define platform_get_drvdata(d) ((d)->p)
#define sysfs_streq(a, b) (strcmp((a), (b)) == 0)
#define sysfs_emit sprintf
#define pr_err(...) ((void)0)
#define DEVICE_ATTR_RO(name) struct device_attribute dev_attr_##name
#define DEVICE_ATTR_WO(name) struct device_attribute dev_attr_##name
#define ATTRIBUTE_GROUPS(name) void *name##_groups __attribute__((unused)) = name##_attrs

struct regmap { unsigned int val[0x94]; };
struct gpio_desc { int input, value; };
struct gpio_descs { struct gpio_desc *desc[4]; };
struct mutex {};
struct work_struct {};
struct delayed_work { struct work_struct w; };
struct device { struct panel *p; };
struct platform_device { struct panel *p; };
struct attribute {};
struct device_attribute { struct attribute attr; };

static unsigned long jiffies, delay;
static void *system_highpri_wq;
static bool fail_schedule, busy_after_disconnect, fail_high, fail_input, fail_route;
static unsigned int writes;
static struct gpio_desc lines[5];
static int gpiod_get_direction(struct gpio_desc *d) { return d->input; }
static int gpiod_get_value(struct gpio_desc *d) { return d->value; }
static int gpiod_direction_output_raw(struct gpio_desc *d, int v)
{
    assert(d == &lines[1] || d == &lines[3]);
    assert(!v && d->input);
    d->input = 0;
    writes++;
    return 0;
}
static int gpiod_set_raw_value(struct gpio_desc *d, int v)
{
    assert(!d->input);
    if (v && fail_high)
        return -EIO;
    d->value = v;
    return 0;
}
static int gpiod_direction_input(struct gpio_desc *d)
{
    assert(fail_high || d->value == 1);
    if (fail_input)
        return -EIO;
    d->input = 1;
    return 0;
}
static int regmap_read(struct regmap *r, int a, unsigned int *v)
{
    *v = r->val[a];
    return 0;
}
static int regmap_clear_bits(struct regmap *r, int a, unsigned int mask)
{
    r->val[a] &= ~mask;
    if (busy_after_disconnect)
        lines[0].value = 1;
    return 0;
}
static int regmap_write(struct regmap *r, int a, unsigned int mask)
{
    assert(a == 0x7c && mask == BIT(21));
    r->val[0x70] &= ~mask;
    return 0;
}
static int regmap_set_bits(struct regmap *r, int a, unsigned int mask)
{
    if (a == 0x8c && fail_route)
        return -EIO;
    r->val[a] |= mask;
    return 0;
}
static bool queue_delayed_work(void *q, struct delayed_work *w, unsigned long ticks)
{
    assert(!delay);
    if (fail_schedule)
        return false;
    delay = ticks;
    return true;
}
static void cancel_delayed_work_sync(struct delayed_work *w) { delay = 0; }

#include "driver.inc"

static struct regmap scu;
static struct gpio_descs pins = {{lines, lines + 1, lines + 2, lines + 3}};
static struct panel p;
static struct device dev = {&p};

static void init(bool bank)
{
    p = (struct panel){.scu = &scu, .lines = &pins, .good = lines + 4, .bank = bank};
    scu.val[STRAP] = bank ? GPID : 0;
    scu.val[ROUTE] = PAIRS | OTHER_PAIRS | BIT(19);
    scu.val[SD_SELECT] = 0;
    for (int i = 0; i < 5; i++)
        lines[i] = (struct gpio_desc){1, 0};
    fail_schedule = busy_after_disconnect = fail_high = fail_input = fail_route = false;
    writes = delay = jiffies = 0;
}
static int request(const char *cmd) { return command_store(&dev, NULL, cmd, strlen(cmd)); }
static void tick(void)
{
    assert(delay);
    jiffies += delay;
    delay = 0;
    release_work(&p.release.w);
}
static void idle(void)
{
    assert(!p.fault && !p.output && !inputs(&p) && !delay);
    assert(scu.val[ROUTE] == (PAIRS | OTHER_PAIRS | BIT(19)));
    assert(scu.val[STRAP] == (p.bank ? GPID : 0));
}
int main(void)
{
    for (int button = 0; button <= 1; button++) {
        init(false);
        scu.val[ROUTE] &= ~PAIRS;
        assert(!can_route(&p));
        lines[2 * button].value = 1;
        assert(can_route(&p) == -EBUSY);
        lines[2 * button].value = -EIO;
        assert(can_route(&p) == -EBUSY);
        scu.val[ROUTE] |= BIT(8 + button);
        assert(!can_route(&p) && !writes);
    }
    for (int bank = 0; bank <= 1; bank++) {
        init(bank);
        assert(request("reset") < 0 && request("bad") < 0);
        lines[2].value = 1;
        assert(request("on") < 0 && !writes);
        lines[2].value = 0;
        assert(request("on") == 2 && p.output == 1 && delay == HZ);
        assert(!check_mux(&p, BIT(8)) && request("on") < 0 && writes == 1);
        tick();
        idle();
        lines[4].value = 1;
        assert(request("reset") == 5 && p.output == 3 && !check_mux(&p, BIT(9)));
        struct platform_device pd = {&p};
        panel_stop(&pd);
        idle();
        assert(request("reset") == -EIO);
    }
    init(true);
    scu.val[ROUTE] &= ~BIT(10);
    assert(can_route(&p) == -EBUSY);
    assert(request("on") < 0 && !writes && scu.val[STRAP] == GPID);
    init(false);
    scu.val[SD_SELECT] = SD2;
    assert(request("on") < 0 && !writes);
    init(false);
    busy_after_disconnect = true;
    assert(request("on") < 0 && !writes);
    idle();
    init(false);
    fail_schedule = true;
    assert(request("on") < 0);
    idle();
    for (int i = 0; i < 3; i++) {
        init(false);
        assert(request("on") == 2);
        fail_high = i == 0;
        fail_input = i == 1;
        fail_route = i == 2;
        tick();
        assert(p.fault && request("on") == -EIO && writes == 1);
        assert(fail_input || lines[1].input);
        assert(fail_route || (scu.val[ROUTE] & PAIRS) == PAIRS);
    }
    for (int stop = 6; stop <= 10; stop++) {
        init(false);
        lines[4].value = 1;
        assert(request("force-off") == 9 && delay == 6 * HZ);
        while (delay) {
            if (stop < 10 && jiffies + delay == stop * HZ)
                lines[4].value = 0;
            tick();
            assert(jiffies <= stop * HZ);
        }
        assert(jiffies == stop * HZ);
        idle();
    }
}

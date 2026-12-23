// Host test of the four read-only board attributes against synthetic I/O.
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>

typedef uint16_t u16;
typedef int8_t s8;
struct nct6775_data
{
    unsigned int update_lock;
};
struct device
{
    struct nct6775_data data;
};
struct device_attribute
{
    int index;
};
#define to_sensor_dev_attr(attr) (attr)
#define dev_get_drvdata(dev) (&(dev)->data)
#define guard(type) (void)
#define sysfs_emit(buf, ...) snprintf(buf, 64, __VA_ARGS__)
static int error;
static u16 expectedReg;
static u16 sample;
static int nct6775_read_value(struct nct6775_data *data, u16 reg, u16 *value)
{
    assert(data && reg == expectedReg);
    *value = sample;
    return error;
}

#include "temps.inc"

static void check(int index, u16 reg, const char *label, u16 raw, const char *result)
{
    struct device dev = {0};
    struct device_attribute attr = {index};
    char buf[64];

    expectedReg = reg;
    sample = raw;
    assert(epycd8_label_show(&dev, &attr, buf) > 0 && !strcmp(buf, label));
    error = -EIO;
    assert(epycd8_temp_show(&dev, &attr, buf) == -EIO);
    error = 0;
    if (result)
        assert(epycd8_temp_show(&dev, &attr, buf) > 0 && !strcmp(buf, result));
    else
        assert(epycd8_temp_show(&dev, &attr, buf) == -ENODATA);
}

int main(void)
{
    check(0, 0x027, "EPYCD8_CARD_SIDE\n", 48, "48000\n");
    check(1, 0x494, "EPYCD8_MB\n", 39, "39000\n");
    check(2, 0x409, "EPYCD8_CPU\n", 0x2f00, "47000\n");
    check(2, 0x409, "EPYCD8_CPU\n", 0x2fe0, "47875\n");
    check(2, 0x409, "EPYCD8_CPU\n", 0, NULL);
    check(2, 0x409, "EPYCD8_CPU\n", 0xffff, NULL);
    check(3, 0x492, "EPYCD8_TR1\n", 0xe2, "-30000\n");
    check(3, 0x492, "EPYCD8_TR1\n", 0xe1, NULL);
    check(3, 0x492, "EPYCD8_TR1\n", 0x80, NULL);
    check(3, 0x492, "EPYCD8_TR1\n", 0x7f, "127000\n");
}

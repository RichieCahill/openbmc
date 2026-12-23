// SPDX-License-Identifier: Apache-2.0
// Supply host feedback to x86-power-control on the EPYCD8 gpio-sim bank.
// This fixture never opens a GPIO controller or addresses physical pins.

#include <err.h>
#include <fcntl.h>
#include <glob.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <systemd/sd-daemon.h>
#include <unistd.h>

static bool level(const char *path)
{
    char value;
    int fd = open(path, O_RDONLY);

    if (fd < 0 || read(fd, &value, 1) != 1 || close(fd) < 0)
        err(1, "%s", path);
    if (value != '0' && value != '1')
        errx(1, "Invalid gpio-sim level in %s", path);
    return value == '1';
}

static void pull(const char *path, bool high)
{
    const char *value = high ? "pull-up" : "pull-down";
    int fd = open(path, O_WRONLY);

    if (fd < 0 || write(fd, value, strlen(value)) != (ssize_t)strlen(value) ||
        close(fd) < 0)
        err(1, "%s", path);
}

int main(void)
{
    glob_t chips = {0};

    // Match only the DT simulator under the gpio-sim driver. Chip numbers
    // depend on probe order, and other GPIO controllers may also be present.
    if (glob("/sys/bus/platform/drivers/gpio-sim/gpio-sim/gpiochip*",
             0, NULL, &chips) || chips.gl_pathc != 1)
        errx(1, "Expected a single EPYCD8 gpio-sim bank");
    if (chdir(chips.gl_pathv[0]) < 0)
        err(1, "gpio-sim bank");
    globfree(&chips);

    // Buttons are active low. Establish idle levels before the controller
    // subscribes to button edges and samples their initial state.
    pull("sim_gpio4/pull", true);
    pull("sim_gpio5/pull", true);
    bool on = level("sim_gpio0/value");
    bool last_power = level("sim_gpio1/value");
    bool last_reset = level("sim_gpio2/value");
    int post_ticks = on && !level("sim_gpio3/value") ? 20 : 0;

    setvbuf(stdout, NULL, _IOLBF, 0);
    puts("EPYCD8_SIM_HOST ready");
    if (sd_notify(0, "READY=1") < 0)
        errx(1, "Could not notify systemd");

    // Sample well inside the shortest configured pulse (500 ms). A held
    // button must produce only one transition, even across a service restart.
    for (;;) {
        usleep(50000);
        bool power = level("sim_gpio1/value");
        bool reset = level("sim_gpio2/value");
        if (power && !last_power) {
            on = !on;
            pull("sim_gpio0/pull", on);
            pull("sim_gpio3/pull", false);
            post_ticks = on ? 20 : 0;
            printf("EPYCD8_SIM_POWER %s\n", on ? "on" : "off");
        } else if (on && reset && !last_reset) {
            pull("sim_gpio3/pull", false);
            post_ticks = 20;
            puts("EPYCD8_SIM_RESET");
        } else if (post_ticks > 0 && --post_ticks == 0) {
            pull("sim_gpio3/pull", true);
            puts("EPYCD8_SIM_POST_COMPLETE");
        }
        last_power = power;
        last_reset = reset;
    }
}

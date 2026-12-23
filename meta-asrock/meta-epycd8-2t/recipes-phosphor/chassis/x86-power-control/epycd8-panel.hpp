// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <fcntl.h>
#include <unistd.h>

#include <cerrno>
#include <optional>
#include <string_view>

namespace power_control::panel
{
// Use only the platform driver's fixed ABI. It arbitrates the shared pins,
// validates the physical state, times each pulse and restores pass-through.
inline std::optional<bool> powerGood()
{
    const int fd = open("/sys/bus/platform/devices/epycd8-panel/power_good",
                        O_RDONLY | O_CLOEXEC);
    if (fd < 0)
    {
        return std::nullopt;
    }
    char data[3];
    const auto size = read(fd, data, sizeof(data));
    if (close(fd) != 0 || size != 2 || data[1] != '\n' ||
        (data[0] != '0' && data[0] != '1'))
    {
        return std::nullopt;
    }
    return data[0] == '1';
}

inline int submit(std::string_view command)
{
    const int fd = open("/sys/bus/platform/devices/epycd8-panel/command",
                        O_WRONLY | O_CLOEXEC);
    if (fd < 0)
    {
        return errno;
    }
    // One sysfs write is one operation. Never replay a short/failed write.
    const auto size = write(fd, command.data(), command.size());
    const int error = size < 0 ? errno : EIO;
    const int closed = close(fd);
    return size == static_cast<ssize_t>(command.size()) && closed == 0 ? 0 : error;
}

// Only the transitions supported by x86-power-control in each state are
// allowed to start a pulse. The driver checks current AB1 again on write.
template <typename State, typename Event>
constexpr std::string_view command(State state, Event event)
{
    const bool graceful = state == State::gracefulTransitionToOff ||
                          state == State::gracefulTransitionToCycleOff;
    switch (event)
    {
        case Event::powerOnRequest:
            return state == State::off ? "on" : "";
        case Event::powerCycleTimerExpired:
            return state == State::cycleOff ? "on" : "";
        case Event::powerOffRequest:
        case Event::powerCycleRequest:
            return state == State::on || graceful ? "force-off" : "";
        case Event::gracefulPowerOffRequest:
        case Event::gracefulPowerCycleRequest:
            return state == State::on ? "soft-off" : "";
        case Event::resetRequest:
            return state == State::on || graceful ? "reset" : "";
        default:
            return {};
    }
}

// Hardware distinguishes a requested restart from a standalone shutdown.
// The kernel can then require cooling readiness before both cycle phases.
template <typename State, typename Event>
constexpr std::string_view hardwareCommand(State state, Event event)
{
    auto op = command(state, event);
    if (op == "force-off" && event == Event::powerCycleRequest)
    {
        return "cycle";
    }
    if (op == "soft-off" && event == Event::gracefulPowerCycleRequest)
    {
        return "soft-cycle";
    }
    return op;
}
} // namespace power_control::panel

// SPDX-License-Identifier: Apache-2.0
#include "epycd8-panel.hpp"

#include <cassert>
#include <fstream>
#include <string>

namespace panel = power_control::panel;

enum class State
{
    on,
    off,
    cycleOff,
    transitionToOff,
    transitionToCycleOff,
    gracefulTransitionToOff,
    gracefulTransitionToCycleOff,
    waitForPowerOK
};

enum class Event
{
    powerOnRequest,
    powerOffRequest,
    powerCycleRequest,
    powerCycleTimerExpired,
    gracefulPowerOffRequest,
    gracefulPowerCycleRequest,
    resetRequest,
    powerButtonPressed,
    resetButtonPressed
};

int main()
{
    using enum State;
    using enum Event;
    using panel::command;

    assert(command(off, powerOnRequest) == "on");
    assert(command(cycleOff, powerCycleTimerExpired) == "on");
    assert(command(on, gracefulPowerOffRequest) == "soft-off");
    assert(command(on, gracefulPowerCycleRequest) == "soft-off");
    for (auto state : {on, gracefulTransitionToOff, gracefulTransitionToCycleOff})
    {
        assert(command(state, resetRequest) == "reset");
        assert(command(state, powerOffRequest) == "force-off");
        assert(command(state, powerCycleRequest) == "force-off");
        assert(command(state, powerOnRequest).empty());
        assert(command(state, powerCycleTimerExpired).empty());
    }

    for (auto state : {on, off, cycleOff, transitionToOff, transitionToCycleOff,
                       waitForPowerOK, gracefulTransitionToOff,
                       gracefulTransitionToCycleOff})
    {
        // Panel edges pass through in hardware, never as a second pulse.
        assert(command(state, powerButtonPressed).empty());
        assert(command(state, resetButtonPressed).empty());
        if (state != on)
        {
            assert(command(state, gracefulPowerOffRequest).empty());
            assert(command(state, gracefulPowerCycleRequest).empty());
        }
    }
    for (auto state : {off, cycleOff, transitionToOff, transitionToCycleOff,
                       waitForPowerOK})
    {
        assert(command(state, resetRequest).empty());
        assert(command(state, powerOffRequest).empty());
        assert(command(state, powerCycleRequest).empty());
        if (state != off)
        {
            assert(command(state, powerOnRequest).empty());
        }
        if (state != cycleOff)
        {
            assert(command(state, powerCycleTimerExpired).empty());
        }
    }

    using panel::hardwareCommand;
    assert(hardwareCommand(on, powerCycleRequest) == "cycle");
    assert(hardwareCommand(on, gracefulPowerCycleRequest) == "soft-cycle");
    assert(hardwareCommand(on, powerOffRequest) == "force-off");
    assert(hardwareCommand(on, gracefulPowerOffRequest) == "soft-off");
    assert(hardwareCommand(gracefulTransitionToOff, powerCycleRequest) == "cycle");
    assert(hardwareCommand(gracefulTransitionToOff, gracefulPowerCycleRequest).empty());
    assert(hardwareCommand(cycleOff, powerCycleTimerExpired) == "on");
    assert(hardwareCommand(off, powerOnRequest) == "on");
    assert(hardwareCommand(on, resetRequest) == "reset");
    assert(hardwareCommand(off, powerCycleRequest).empty());

    // Missing or malformed feedback is never treated as power-off.
    assert(!panel::powerGood().has_value());
    for (auto value : {"", "1", "2\n", "00\n", "1\n0", " 1\n"})
    {
        std::ofstream("power_good") << value;
        assert(!panel::powerGood().has_value());
    }
    std::ofstream("power_good") << "0\n";
    assert(panel::powerGood() == false);
    std::ofstream("power_good") << "1\n";
    assert(panel::powerGood() == true);

    assert(panel::submit("on") == ENOENT);
    for (auto value : {"on", "soft-off", "force-off", "reset", "cycle", "soft-cycle"})
    {
        std::ofstream("command").close();
        assert(panel::submit(value) == 0);
        std::string written;
        std::getline(std::ifstream("command"), written, '\0');
        assert(written == value);
    }
}

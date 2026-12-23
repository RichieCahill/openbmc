// SPDX-License-Identifier: Apache-2.0
#include "epycd8-login.hpp"

#include <array>
#include <cassert>
#include <chrono>

using namespace std::chrono_literals;
using Limit = epycd8::LoginLimit<15>;
using Time = std::chrono::steady_clock::time_point;
constexpr Time start{};

static void fail(Limit& limit, Time time, std::uint8_t id = 1)
{
    Limit::Attempt attempt;
    assert(limit.reserve(attempt, id, time));
    assert(attempt.matches(id));
    assert(!attempt.matches(0));
    limit.finish(attempt, false, time);
    // Session cleanup may run after either explicit completion path.
    limit.finish(attempt, false, time);
    assert(!attempt.matches(id));
}

static void testPause()
{
    Limit limit;
    for (int i = 0; i < 5; ++i)
    {
        fail(limit, start + i * 1s);
    }
    assert(!limit.allowed(1, start + 4s));
    assert(limit.allowed(2, start + 4s));
    Limit::Attempt refused;
    assert(!limit.reserve(refused, 1, start + 63s));
    assert(!refused.matches(1));
    assert(!limit.allowed(1, start + 64s - 1ns));
    // A denied retry cannot restart the pause. Expiry restores all slots.
    for (int i = 0; i < 5; ++i)
    {
        fail(limit, start + 64s);
    }
    assert(!limit.allowed(1, start + 64s));
    assert(limit.allowed(1, start + 124s));
}

static void testWindow()
{
    Limit limit;
    fail(limit, start);
    for (int i = 1; i < 4; ++i)
    {
        fail(limit, start + i * 10s);
    }
    // At exactly 300 s only the oldest failure expires.
    fail(limit, start + 300s);
    assert(limit.allowed(1, start + 300s));
    fail(limit, start + 301s);
    assert(!limit.allowed(1, start + 360s));
    assert(limit.allowed(1, start + 361s));

    for (int i = 0; i < 4; ++i)
    {
        fail(limit, start + 400s);
    }
    fail(limit, start + 700s - 1ns);
    assert(!limit.allowed(1, start + 700s));
    assert(limit.allowed(1, start + 760s));
}

static void testSessions()
{
    Limit limit;
    std::array<Limit::Attempt, 5> pending{};
    for (auto& attempt : pending)
    {
        assert(limit.reserve(attempt, 15, start));
        assert(!limit.reserve(attempt, 1, start));
        assert(!attempt.matches(1));
    }
    assert(!limit.allowed(15, start));
    assert(limit.allowed(1, start));
    limit.finish(pending[0], false, start);
    assert(!limit.allowed(15, start));
    limit.finish(pending[1], true, start);
    limit.finish(pending[1], false, start);
    // The previous failure and the successful attempt freed two slots.
    // The other three reservations still count.
    fail(limit, start + 1s, 15);
    fail(limit, start + 1s, 15);
    assert(!limit.allowed(15, start + 1s));
    for (auto& attempt : pending)
    {
        limit.finish(attempt, false, start + 3s);
    }
    assert(!limit.allowed(15, start + 62s));
    assert(limit.allowed(15, start + 63s));
}

static void testIds()
{
    Limit limit;
    Limit::Attempt attempt;
    for (unsigned id = 0; id < 256; ++id)
    {
        const bool valid = id >= 1 && id <= 15;
        assert(limit.allowed(id, start) == valid);
        assert(limit.reserve(attempt, id, start) == valid);
        assert(attempt.matches(id) == valid);
        limit.finish(attempt, false, start);
    }
    for (unsigned id = 1; id <= 15; ++id)
    {
        for (int i = 0; i < 4; ++i)
        {
            fail(limit, start + 1s, id);
        }
        assert(!limit.allowed(id, start + 1s));
    }
}

int main()
{
    testPause();
    testWindow();
    testSessions();
    testIds();
}

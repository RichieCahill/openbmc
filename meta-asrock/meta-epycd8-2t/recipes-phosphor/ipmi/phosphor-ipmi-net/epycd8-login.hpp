// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <utility>

namespace epycd8
{

// The daemon processes setup and cleanup on one event loop. Each issued
// challenge reserves one place until success, failure, replacement or timeout.
// The fixed table is indexed only by server-side IPMI user IDs.
template <std::uint8_t maxUsers>
class LoginLimit
{
    using Clock = std::chrono::steady_clock;
    using Time = Clock::time_point;
    static constexpr std::size_t limit = 5;
    static constexpr std::chrono::seconds window{300};
    static constexpr std::chrono::seconds pause{60};

    struct Account
    {
        std::array<Time, limit> failures{};
        std::size_t count = 0;
        std::size_t pending = 0;

        void expire(Time now)
        {
            if (count == limit)
            {
                // Always serve the full pause, even when an older failure
                // would have left the rolling window in the meantime.
                if (now - failures.back() >= pause)
                {
                    count = 0;
                }
                return;
            }
            std::size_t kept = 0;
            for (std::size_t i = 0; i < count; ++i)
            {
                if (now - failures[i] < window)
                {
                    failures[kept++] = failures[i];
                }
            }
            count = kept;
        }
    };

    std::array<Account, maxUsers> accounts{};

  public:
    class Attempt
    {
        friend class LoginLimit;
        std::uint8_t user = 0;

      public:
        Attempt() = default;
        Attempt(const Attempt&) = delete;
        Attempt& operator=(const Attempt&) = delete;

        bool matches(std::uint8_t id) const
        {
            return user != 0 && user == id;
        }
    };

    bool allowed(std::uint8_t id, Time now = Clock::now())
    {
        if (id == 0 || id > maxUsers)
        {
            return false;
        }
        auto& account = accounts[id - 1];
        account.expire(now);
        return account.count + account.pending < limit;
    }

    bool reserve(Attempt& attempt, std::uint8_t id, Time now = Clock::now())
    {
        if (attempt.user != 0 || !allowed(id, now))
        {
            return false;
        }
        ++accounts[id - 1].pending;
        attempt.user = id;
        return true;
    }

    void finish(Attempt& attempt, bool success, Time now = Clock::now())
    {
        const auto id = std::exchange(attempt.user, 0);
        if (id == 0)
        {
            return; // Never charged, or already settled before cleanup.
        }
        auto& account = accounts[id - 1];
        --account.pending;
        if (success)
        {
            account.count = 0;
            return;
        }
        // A reservation guarantees count + pending <= limit. An outstanding
        // attempt can finish even when the account admits no new challenges.
        account.expire(now);
        account.failures[account.count++] = now;
    }
};

} // namespace epycd8

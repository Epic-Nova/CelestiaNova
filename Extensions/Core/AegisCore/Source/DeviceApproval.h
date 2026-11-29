#pragma once

#include <chrono>
#include <optional>

namespace AegisLogin {

enum class Phase { SignedOut, Starting, AwaitingApproval, Connected, Expired, Failed, LocalSession };

struct DeviceTiming {
    using Clock = std::chrono::steady_clock;

    Clock::time_point expiry;
    Clock::time_point nextPoll;
    std::chrono::seconds interval;

    static std::optional<DeviceTiming> Start(Clock::time_point now, unsigned expiresIn, unsigned intervalIn) {
        if (expiresIn == 0 || expiresIn > 600 || intervalIn == 0 || intervalIn > expiresIn) return std::nullopt;
        const auto interval = std::chrono::seconds(intervalIn);
        return DeviceTiming{now + std::chrono::seconds(expiresIn), now + interval, interval};
    }

    bool Expired(Clock::time_point now) const { return now >= expiry; }
    bool CanPoll(Clock::time_point now) const { return now >= nextPoll && !Expired(now); }

    void BackOff(Clock::time_point now, bool slowDown) {
        if (slowDown) interval += std::chrono::seconds(5);
        else interval *= 2;
        if (interval > std::chrono::seconds(600)) interval = std::chrono::seconds(600);
        nextPoll = now + interval;
    }
};

} // namespace AegisLogin

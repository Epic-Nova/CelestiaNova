#pragma once

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <limits>
#include <mutex>
#include <stdexcept>
#include <vector>

namespace Gateway::Routing {

// Versioned identity and relative capacity only. Hostnames, credentials and
// backend addresses are never supplied to a scheduling implementation.
struct Candidate {
    std::uint64_t term;
    std::uint64_t revision;
    std::uint32_t slot;
    std::uint32_t weight;
};

static_assert(sizeof(Candidate) == 24);
constexpr auto Unavailable = std::numeric_limits<std::uint32_t>::max();

#ifdef NOVA_GATEWAY_RUST
struct RustScheduler;
extern "C" {
    RustScheduler* nova_gateway_scheduler_new(std::uint32_t limit) noexcept;
    std::uint32_t nova_gateway_reserve(const RustScheduler*, const Candidate*, std::size_t count) noexcept;
    void nova_gateway_finish(const RustScheduler*, Candidate, std::uint64_t latencyUs, std::uint32_t failed) noexcept;
    void nova_gateway_scheduler_free(RustScheduler*) noexcept;
}

class Scheduler {
public:
    explicit Scheduler(std::uint32_t limit) : handle_(nova_gateway_scheduler_new(limit)) {
        if (!handle_) throw std::runtime_error("Gateway scheduler unavailable.");
    }
    ~Scheduler() { nova_gateway_scheduler_free(handle_); }
    Scheduler(const Scheduler&) = delete;
    Scheduler& operator=(const Scheduler&) = delete;

    std::uint32_t Reserve(const std::vector<Candidate>& rows) {
        return nova_gateway_reserve(handle_, rows.data(), rows.size());
    }
    void Finish(Candidate row, std::uint64_t latencyUs, bool failed) {
        nova_gateway_finish(handle_, row, latencyUs, failed);
    }

private:
    RustScheduler* handle_;
};
#else
// Portable builds without a Rust toolchain retain the same fail-closed
// admission and concurrency limits, with weighted round-robin scheduling.
class Scheduler {
    using Clock = std::chrono::steady_clock;
    struct State {
        std::uint64_t term, revision;
        std::uint32_t active;
        int credit;
        Clock::time_point retry;
    };
    std::array<State, 128> states_{};
    std::mutex mutex_;
    const std::uint32_t limit_;

public:
    explicit Scheduler(std::uint32_t limit) : limit_(limit) {}
    std::uint32_t Reserve(const std::vector<Candidate>& rows) {
        std::lock_guard<std::mutex> lock(mutex_);
        const auto now = Clock::now();
        auto slot = Unavailable;
        int best = 0, total = 0;
        for (const auto& candidate : rows) {
            auto& state = states_.at(candidate.slot);
            if (state.term != candidate.term || state.revision != candidate.revision)
                state = {candidate.term, candidate.revision, 0, 0, {}};
            if (state.active >= limit_ || now < state.retry) continue;
            const auto weight = static_cast<int>(candidate.weight);
            total += weight;
            state.credit = std::clamp(state.credit, -12800, 12800) + weight;
            if (slot == Unavailable || state.credit > best) {
                best = state.credit;
                slot = candidate.slot;
            }
        }
        if (slot != Unavailable) {
            states_[slot].credit -= total;
            ++states_[slot].active;
        }
        return slot;
    }
    void Finish(Candidate row, std::uint64_t, bool failed) {
        std::lock_guard<std::mutex> lock(mutex_);
        auto& state = states_.at(row.slot);
        if (state.term != row.term || state.revision != row.revision || !state.active) return;
        --state.active;
        if (failed) state.retry = Clock::now() + std::chrono::milliseconds(200);
    }
};
#endif

} // namespace Gateway::Routing

#pragma once

#include "AuthHealthSnapshot.h"
#include <atomic>
#include <algorithm>
#include <condition_variable>
#include <functional>
#include <memory>
#include <mutex>
#include <thread>

namespace AuthenticationHealth {

class Monitor {
public:
    using Completion = std::function<void(bool, unsigned long, std::string)>;
    using Fetch = std::function<void(Completion)>;

    explicit Monitor(Fetch fetch, bool enabled, std::chrono::milliseconds interval = std::chrono::seconds(30))
        : State_(std::make_shared<State>()) {
        State_->enabled = enabled;
        if (enabled) Worker_ = std::thread([state = State_, fetch = std::move(fetch), interval] {
            std::unique_lock<std::mutex> lock(state->mutex);
            while (!state->stopping) {
                state->inFlight = true;
                const auto start = std::chrono::steady_clock::now();
                const auto once = std::make_shared<std::atomic<bool>>(false);
                const Completion complete = [state, start, once](bool accepted, unsigned long status, std::string body) {
                    if (once->exchange(true)) return;
                    const auto snapshot = accepted && status == 200 ? Sanitize(body) : std::nullopt;
                    std::lock_guard<std::mutex> completed(state->mutex);
                    state->completed = true;
                    state->fetchSucceeded = snapshot.has_value();
                    state->observedAt = Timestamp();
                    state->latencyMs = std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - start).count();
                    state->httpStatus = status <= 599 ? status : 0;
                    state->observation = snapshot ? "probe_succeeded" : accepted && status == 200 ? "invalid_response" : "request_failed";
                    if (snapshot) state->snapshot = *snapshot;
                    state->inFlight = false;
                    state->changed.notify_all();
                };
                lock.unlock();
                try { fetch(complete); } catch (...) { complete(false, 0, {}); }
                lock.lock();
                // The broker guarantees completion even on a rejected dispatch. Its
                // bounded HTTP workers are drained before extension DLLs unload.
                state->changed.wait(lock, [state] { return !state->inFlight; });
                if (!state->stopping) state->changed.wait_until(lock, start + interval, [state] { return state->stopping; });
            }
        });
    }

    Monitor(const Monitor&) = delete;
    Monitor& operator=(const Monitor&) = delete;
    ~Monitor() { Stop(); }

    void Stop() {
        {
            std::lock_guard<std::mutex> lock(State_->mutex);
            State_->stopping = true;
            State_->changed.notify_all();
        }
        if (Worker_.joinable()) Worker_.join();
    }

    nlohmann::json Report(Clock::time_point now = Clock::now()) const {
        std::lock_guard<std::mutex> lock(State_->mutex);
        auto report = WithFreshness(State_->snapshot, now);
        if (State_->completed && !State_->fetchSucceeded) {
            report["status"] = "degraded";
            report["duration_ms"] = nullptr;
            for (const auto* key : ComponentKeys) {
                report["components"][key]["status"] = "unknown";
                report["components"][key]["duration_ms"] = nullptr;
                report["components"][key]["observation"] = State_->observation;
            }
        }
        if (!State_->enabled || State_->stopping) report["status"] = "unknown";
        nlohmann::json observedAt = State_->observedAt.empty() ? nlohmann::json(nullptr) : nlohmann::json(State_->observedAt);
        const auto sourceTime = ParseTimestamp(report.at("measured_at"));
        nlohmann::json age = nullptr;
        if (sourceTime) age = std::max<std::int64_t>(0, std::chrono::duration_cast<std::chrono::seconds>(now - *sourceTime).count());
        report["reporter"] = {
            {"enabled", State_->enabled}, {"in_flight", State_->inFlight},
            {"fetch_succeeded", State_->completed && State_->fetchSucceeded && !State_->stopping},
            {"observation", !State_->enabled ? "not_configured" : State_->stopping ? "stopped" : State_->observation},
            {"measured_at", observedAt}, {"latency_ms", State_->completed ? nlohmann::json(State_->latencyMs) : nlohmann::json(nullptr)},
            {"http_status", State_->httpStatus}, {"interval_seconds", 30}, {"stale_after_seconds", StaleAfterSeconds}, {"age_seconds", age}
        };
        return report;
    }

private:
    struct State {
        std::mutex mutex;
        std::condition_variable changed;
        bool enabled = false;
        bool stopping = false;
        bool inFlight = false;
        bool completed = false;
        bool fetchSucceeded = false;
        std::string observedAt;
        std::string observation = "not_measured";
        std::int64_t latencyMs = 0;
        unsigned long httpStatus = 0;
        nlohmann::json snapshot = EmptySnapshot();
    };
    std::shared_ptr<State> State_;
    std::thread Worker_;
};

} // namespace AuthenticationHealth

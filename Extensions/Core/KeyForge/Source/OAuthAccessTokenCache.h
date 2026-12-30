#pragma once

#include <algorithm>
#include <chrono>
#include <functional>
#include <map>
#include <mutex>
#include <string>
#include <utility>
#include <vector>

namespace KeyForge {
// Process memory only. Tokens never enter the vault, public leases or logs.
class OAuthAccessTokenCache {
public:
    using Clock = std::chrono::steady_clock;
    struct Result { std::string token; unsigned long status = 0; };
    using Callback = std::function<void(Result)>;

    static std::chrono::seconds Lifetime(unsigned serverSeconds, unsigned requestedSeconds) {
        const auto bounded = std::min({serverSeconds, requestedSeconds, 3600U});
        return std::chrono::seconds(bounded > 15 ? bounded - 15 : 0);
    }

    // True means this caller owns the one new grant request. A cache hit or
    // an existing grant completes its callback without another OAuth request.
    bool Acquire(const std::string& key, Callback callback, Clock::time_point now = Clock::now()) {
        Result ready;
        bool deliver = false, start = false;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            Prune(now);
            const auto found = entries_.find(key);
            if (stopping_) deliver = true;
            else if (found != entries_.end()) { ready = {found->second.token, 200}; deliver = true; }
            else {
                auto pending = pending_.find(key);
                if (pending == pending_.end()) {
                    if (entries_.size() + pending_.size() >= 32) deliver = true;
                    else { pending = pending_.emplace(key, std::vector<Callback>{}).first; start = true; }
                }
                if (!deliver) {
                    if (pending->second.size() >= 64) deliver = true;
                    else pending->second.push_back(std::move(callback));
                }
            }
        }
        if (deliver && callback) callback(std::move(ready));
        return start;
    }

    void Complete(const std::string& key, Result result, Clock::time_point expires) {
        std::vector<Callback> callbacks;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            const auto pending = pending_.find(key);
            if (pending == pending_.end()) return;
            callbacks = std::move(pending->second); pending_.erase(pending);
            if (!stopping_ && !result.token.empty() && expires > Clock::now()) entries_[key] = {result.token, expires};
            if (stopping_) result = {};
        }
        for (auto& callback : callbacks) { try { if (callback) callback(result); } catch (...) {} }
    }

    void Invalidate(const std::string& key, const std::string& rejectedToken) {
        std::lock_guard<std::mutex> lock(mutex_);
        const auto found = entries_.find(key);
        if (found != entries_.end() && found->second.token == rejectedToken) entries_.erase(found);
    }

    void Stop() {
        std::map<std::string, std::vector<Callback>> pending;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            stopping_ = true; entries_.clear(); pending.swap(pending_);
        }
        for (auto& grant : pending) for (auto& callback : grant.second) { try { if (callback) callback({}); } catch (...) {} }
    }

private:
    struct Entry { std::string token; Clock::time_point expires; };
    void Prune(Clock::time_point now) {
        for (auto iterator = entries_.begin(); iterator != entries_.end();) {
            if (iterator->second.expires <= now) iterator = entries_.erase(iterator); else ++iterator;
        }
    }
    std::mutex mutex_;
    bool stopping_ = false;
    std::map<std::string, Entry> entries_;
    std::map<std::string, std::vector<Callback>> pending_;
};
}

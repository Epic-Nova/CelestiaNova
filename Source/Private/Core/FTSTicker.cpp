#include "Core/FTSTicker.h"

#include <algorithm>
#include <vector>

namespace Core {

FTSTicker& FTSTicker::GetCoreTicker() {
    static FTSTicker instance;
    return instance;
}

FTSTicker::FDelegateHandle FTSTicker::AddTicker(FTickDelegate delegate, float tickIntervalSeconds) {
    auto entry = std::make_shared<FTickEntry>();
    entry->Handle.Id = NextId_.fetch_add(1, std::memory_order_relaxed);
    entry->Delegate = std::move(delegate);
    entry->IntervalSeconds = tickIntervalSeconds < 0.0f ? 0.0f : tickIntervalSeconds;
    std::lock_guard<std::mutex> lock(Mutex_);
    Entries_.push_back(entry);
    return entry->Handle;
}

void FTSTicker::RemoveTicker(FDelegateHandle handle) {
    if (!handle.IsValid()) return;
    std::unique_lock<std::mutex> lock(Mutex_);
    const auto found = std::find_if(Entries_.begin(), Entries_.end(), [handle](const auto& entry) {
        return entry->Handle.Id == handle.Id;
    });
    if (found == Entries_.end()) return;
    const auto entry = *found;
    entry->PendingRemoval = true;
    if (entry->Active) {
        // Capture destructors and callbacks cannot wait for themselves.
        if (entry->ActiveThread == std::this_thread::get_id()) return;
        Drained_.wait(lock, [&entry] { return !entry->Active; });
        return;
    }
    entry->Active = true;
    entry->ActiveThread = std::this_thread::get_id();
    lock.unlock();
    // Never destroy captures under Mutex_: destructors may reenter the ticker.
    // Shared snapshots retain only Core-owned state once this is cleared.
    entry->Delegate = {};
    lock.lock();
    entry->Active = false;
    entry->ActiveThread = {};
    Entries_.erase(std::remove(Entries_.begin(), Entries_.end(), entry), Entries_.end());
    Drained_.notify_all();
}

void FTSTicker::Tick(float deltaSeconds) {
    std::vector<std::shared_ptr<FTickEntry>> toFire;
    {
        std::lock_guard<std::mutex> lock(Mutex_);
        for (const auto& entry : Entries_) {
            if (entry->PendingRemoval) continue;
            entry->Accumulator += deltaSeconds;
            if (entry->Accumulator >= entry->IntervalSeconds) toFire.push_back(entry);
        }
    }
    for (const auto& entry : toFire) {
        std::unique_lock<std::mutex> lock(Mutex_);
        // Removal and callback admission share the same lock. A queued
        // snapshot cannot start a callback after its removal was requested.
        if (entry->PendingRemoval || entry->Active) continue;
        entry->Active = true;
        entry->ActiveThread = std::this_thread::get_id();
        const float elapsed = entry->Accumulator;
        lock.unlock();
        bool keepAlive = false;
        try { keepAlive = entry->Delegate(elapsed); }
        catch (...) { keepAlive = false; }
        lock.lock();
        if (!keepAlive) entry->PendingRemoval = true;
        if (!entry->PendingRemoval) {
            // Preserve overshoot, including elapsed time added by a concurrent
            // tick while this delegate was already active.
            entry->Accumulator = std::max(0.0f, entry->Accumulator - entry->IntervalSeconds);
        } else {
            lock.unlock();
            entry->Delegate = {};
            lock.lock();
            Entries_.erase(std::remove(Entries_.begin(), Entries_.end(), entry), Entries_.end());
        }
        entry->Active = false;
        entry->ActiveThread = {};
        Drained_.notify_all();
    }
}

} // namespace Core

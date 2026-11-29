#include "Core/FTSTicker.h"
#include <atomic>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <iostream>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <vector>

static void Require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

int main() {
    try {
        auto& ticker = Core::FTSTicker::GetCoreTicker();
        auto capture = std::make_shared<int>(1);
        std::weak_ptr<int> lifetime = capture;
        auto idle = ticker.AddTicker([capture](float) { return true; });
        capture.reset();
        ticker.RemoveTicker(idle);
        Require(lifetime.expired(), "idle removal retained DLL-owned delegate until a later Tick");

        std::mutex mutex; std::condition_variable changed; bool entered = false, released = false;
        std::atomic<bool> removed{false};
        capture = std::make_shared<int>(2); lifetime = capture;
        auto running = ticker.AddTicker([&, capture](float) {
            std::unique_lock<std::mutex> lock(mutex); entered = true; changed.notify_all();
            changed.wait(lock, [&] { return released; }); return true;
        });
        capture.reset();
        std::thread ticking([&] { ticker.Tick(.1f); });
        { std::unique_lock<std::mutex> lock(mutex); changed.wait(lock, [&] { return entered; }); }
        std::thread removing([&] { ticker.RemoveTicker(running); removed = true; });
        std::this_thread::sleep_for(std::chrono::milliseconds(30));
        const bool prematurelyRemoved = removed.load();
        { std::lock_guard<std::mutex> lock(mutex); released = true; changed.notify_all(); }
        ticking.join(); removing.join();
        Require(!prematurelyRemoved, "removal returned while DLL callback was still active");
        Require(lifetime.expired(), "active callback capture survived completed removal");

        Core::FTSTicker::FDelegateHandle self;
        capture = std::make_shared<int>(3); lifetime = capture;
        self = ticker.AddTicker([&, capture](float) { ticker.RemoveTicker(self); return true; });
        capture.reset(); ticker.Tick(.1f);
        Require(lifetime.expired(), "self-removing callback capture retained after callback returned");

        capture = std::make_shared<int>(4); lifetime = capture;
        ticker.AddTicker([capture](float) -> bool { throw std::runtime_error("synthetic callback failure"); });
        capture.reset(); ticker.Tick(.1f);
        Require(lifetime.expired(), "throwing callback capture was not retired before Tick returned");

        int unwanted = 0; Core::FTSTicker::FDelegateHandle other;
        auto first = ticker.AddTicker([&](float) { ticker.RemoveTicker(other); return false; });
        other = ticker.AddTicker([&](float) { ++unwanted; return true; });
        ticker.Tick(.1f); ticker.RemoveTicker(first);
        Require(unwanted == 0, "removed queued callback was admitted after removal");

        std::vector<Core::FTSTicker::FDelegateHandle> growth;
        int followup = 0;
        ticker.AddTicker([&](float) {
            for (int i = 0; i < 8192; ++i) growth.push_back(ticker.AddTicker([](float) { return true; }, 1000));
            return false;
        });
        ticker.AddTicker([&](float) { ++followup; return false; });
        ticker.Tick(.1f);
        Require(followup == 1, "callback registration invalidated the active tick snapshot");
        for (auto handle : growth) ticker.RemoveTicker(handle);

        struct Reenter {
            Core::FTSTicker& ticker;
            explicit Reenter(Core::FTSTicker& value) : ticker(value) {}
            ~Reenter() { auto handle = ticker.AddTicker([](float) { return true; }); ticker.RemoveTicker(handle); }
        };
        auto nested = std::make_shared<Reenter>(ticker);
        auto reentrant = ticker.AddTicker([nested](float) { return true; });
        nested.reset(); ticker.RemoveTicker(reentrant);

        float elapsed = 0;
        auto interval = ticker.AddTicker([&](float delta) { elapsed = delta; return true; }, 1.f);
        ticker.Tick(1.5f); Require(std::abs(elapsed - 1.5f) < .001f, "initial elapsed time changed");
        ticker.Tick(.5f); Require(std::abs(elapsed - 1.f) < .001f, "ticker lost interval overshoot");
        ticker.RemoveTicker(interval);
        std::cout << "ticker lifetime regressions passed\n";
    } catch (const std::exception& failure) {
        std::cerr << failure.what() << '\n'; return 1;
    }
}

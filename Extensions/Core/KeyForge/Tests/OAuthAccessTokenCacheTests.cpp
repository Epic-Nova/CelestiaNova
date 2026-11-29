#include "../Source/OAuthAccessTokenCache.h"
#include <iostream>
#include <stdexcept>
#include <thread>
#include <atomic>

int main() {
    unsigned checks = 0;
    const auto check = [&](bool value) { ++checks; if (!value) throw std::runtime_error("OAuth cache check failed: " + std::to_string(checks)); };
    using Cache = KeyForge::OAuthAccessTokenCache;
    Cache cache;
    unsigned grants = 0, gets = 0, posts = 0, failedPosts = 0;
    const auto now = Cache::Clock::now();
    const auto get = [&](Cache::Result result) { if (!result.token.empty()) ++gets; };
    if (cache.Acquire("exact-grant-key", get)) ++grants;
    check(grants == 1 && gets == 0);
    check(!cache.Acquire("exact-grant-key", get));
    cache.Complete("exact-grant-key", {"fixture-token", 200}, now + std::chrono::seconds(60));
    check(gets == 2);
    for (unsigned i=0;i<20;++i) check(!cache.Acquire("exact-grant-key", get));
    check(gets == 22 && grants == 1);
    check(!cache.Acquire("exact-grant-key", [&](Cache::Result result) { if (!result.token.empty()) ++posts; }));
    check(posts == 1 && grants == 1);
    // A denied POST is delivered once, then invalidates only this grant.
    check(!cache.Acquire("exact-grant-key", [&](Cache::Result result) {
        ++failedPosts; cache.Invalidate("exact-grant-key", result.token);
    }));
    check(failedPosts == 1 && grants == 1);
    check(cache.Acquire("exact-grant-key", get));
    ++grants;
    cache.Complete("exact-grant-key", {"replacement-fixture-token",200}, now + std::chrono::seconds(60));
    check(failedPosts == 1 && grants == 2);
    cache.Invalidate("exact-grant-key", "fixture-token");
    check(!cache.Acquire("exact-grant-key", get));
    check(cache.Acquire("exact-grant-key", get, now + std::chrono::seconds(61)));
    cache.Complete("exact-grant-key", {"new-fixture-token",200}, now + std::chrono::seconds(120));
    check(Cache::Lifetime(300,600).count() == 285);
    check(Cache::Lifetime(600,300).count() == 285);
    check(Cache::Lifetime(5,300).count() == 0);
    check(Cache::Lifetime(10000,10000).count() == 3585);
    check(cache.Acquire("different-scope-key", get));
    cache.Complete("different-scope-key", {{},403}, {});
    check(cache.Acquire("different-scope-key", get));
    cache.Complete("different-scope-key", {{},429}, {});
    check(cache.Acquire("different-scope-key", get));
    cache.Complete("different-scope-key", {{},0}, {});
    Cache concurrent;
    std::atomic<unsigned> leaders{0}, callbacks{0};
    std::vector<std::thread> workers;
    for (unsigned i=0;i<16;++i) workers.emplace_back([&] {
        if (concurrent.Acquire("one-grant", [&](Cache::Result result) { if (!result.token.empty()) ++callbacks; })) ++leaders;
    });
    for (auto& worker : workers) worker.join();
    check(leaders == 1 && callbacks == 0);
    concurrent.Complete("one-grant", {"concurrent-fixture-token",200}, now + std::chrono::seconds(60));
    check(callbacks == 16);
    Cache bounded;
    unsigned rejected = 0;
    for (unsigned i=0;i<32;++i) check(bounded.Acquire(std::to_string(i), [](Cache::Result) {}));
    check(!bounded.Acquire("overflow", [&](Cache::Result value) { if (value.token.empty()) ++rejected; }));
    check(rejected == 1);
    bounded.Stop();
    check(!bounded.Acquire("after-stop", [&](Cache::Result value) { if (value.token.empty()) ++rejected; }));
    check(rejected == 2);
    cache.Stop();
    std::cout << checks << " OAuth token reuse, expiry, singleflight, bounds and no-replay checks passed\n";
}

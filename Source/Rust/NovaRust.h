#pragma once
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <stdexcept>
#include <utility>
#include "ExtensionSpecific/INovaCapabilityProvider.h"

namespace NovaRust {
struct HostV1 {
    std::uint32_t version, size;
    std::int32_t (*health)(const std::uint8_t*, std::size_t);
    std::size_t (*certificate)(const std::uint8_t*, std::size_t, std::uint32_t, std::uint8_t*, std::size_t);
};
extern "C" {
    void* nova_rust_start_v1(const HostV1*);
    std::int32_t nova_rust_health_v1(const void*, std::uint8_t*, std::size_t);
    void nova_rust_stop_v1(void*);
}

class Service final {
    mutable std::mutex guard_;
    void* handle_ = nullptr;
public:
    void Start(const HostV1& host) {
        std::lock_guard<std::mutex> lock(guard_);
        if (!handle_) handle_ = nova_rust_start_v1(&host);
        if (!handle_) throw std::runtime_error("Rust service startup failed. Check configuration, credentials and listener.");
    }
    Core::NovaHealthSnapshot Health() const {
        std::lock_guard<std::mutex> lock(guard_);
        if (!handle_) return {"unknown", "Service inactive.", ""};
        std::uint8_t message[1024]{};
        const auto status = nova_rust_health_v1(handle_, message, sizeof(message));
        if (status < 0) return {"unhealthy", "Rust health provider failed.", ""};
        return {status ? "healthy" : "degraded", reinterpret_cast<const char*>(message), ""};
    }
    void Stop() {
        std::lock_guard<std::mutex> lock(guard_);
        nova_rust_stop_v1(std::exchange(handle_, nullptr));
    }
    ~Service() { Stop(); }
};
}

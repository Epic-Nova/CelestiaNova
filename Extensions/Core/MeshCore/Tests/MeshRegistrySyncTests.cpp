#include "../Source/MeshRegistrySync.h"

#include <chrono>
#include <iostream>
#include <thread>

int main(int argc, char** argv) {
    using namespace std::chrono_literals;
    using Sync = MeshCore::MeshRegistrySync;
    if (argc != 3 && argc != 4) return 2;
    const bool retry = argc == 4 && std::string(argv[3]) == "retry";
    try {
        const auto expires = MeshCore::MeshRegistryClock::now() + 30s;
        MeshCore::HeartbeatSource source{"p2", "https://test.invalid", [expires] {
            return MeshCore::MeshElection{7, "p1", "p1", expires};
        }};
        Sync sync(argv[1], argv[2], source);
        const auto deadline = std::chrono::steady_clock::now() + 5s;
        while (sync.GetStatus() == Sync::Status::Starting && std::chrono::steady_clock::now() < deadline)
            std::this_thread::sleep_for(5ms);
        if (retry) {
            if (sync.GetStatus() != Sync::Status::Unavailable) return 4;
            while (sync.GetStatus() == Sync::Status::Unavailable && std::chrono::steady_clock::now() < deadline)
                std::this_thread::sleep_for(5ms);
        }
        switch (sync.GetStatus()) {
            case Sync::Status::Primary: std::cout << "primary\n"; break;
            case Sync::Status::Replica: std::cout << "replica\n"; break;
            case Sync::Status::Unavailable: std::cout << "unavailable\n"; break;
            default: return 3;
        }
    } catch (const std::exception&) {
        std::cout << "invalid\n";
    }
}

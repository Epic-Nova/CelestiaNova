#include "ProviderPlacement.h"

#include <cstdlib>
#include <fstream>
#include <iostream>
#include <iterator>

int main() {
    const auto* registry = std::getenv("FIXTURE_PROVIDER_REGISTRY_FILE");
    if (!registry) return 1;
    try {
        const auto listener = AuthenticationProviders::StartPlacement([registry](auto complete) {
            std::ifstream input(registry, std::ios::binary);
            if (!input) {
                complete(std::nullopt);
                return;
            }
            complete(std::string(std::istreambuf_iterator<char>(input), std::istreambuf_iterator<char>()));
        });
        if (!listener || !listener->IsListening()) return 1;
        std::cout << "ready" << std::endl;
        std::cin.get();
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}

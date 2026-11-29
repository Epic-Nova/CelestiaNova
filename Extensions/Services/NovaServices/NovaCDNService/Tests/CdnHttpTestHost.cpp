#include "CdnRuntime.h"

#include <exception>
#include <iostream>

int main() {
    try {
        const auto service = NovaCDN::StartCdnRuntime();
        if (!service || !service->IsReady()) return 1;
        std::cout << "ready" << std::endl;
        std::cin.get();
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}

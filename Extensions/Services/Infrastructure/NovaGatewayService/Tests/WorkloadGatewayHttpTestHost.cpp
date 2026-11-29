#include "WorkloadGatewayRuntime.h"

#include <exception>
#include <iostream>

int main(int argc, const char* argv[]) {
    try {
        const auto gateway = Gateway::StartWorkloadGateway(argc > 1 ? argv[1] : "");
        std::cout << "ready" << std::endl;
        std::cin.get();
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}

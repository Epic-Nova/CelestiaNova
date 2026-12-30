#include "Core/IExtensionInterface.h"
#include <iostream>
#include <filesystem>
#include "Core/ExtensionRegistry.h"
#include <string>
#include <dlfcn.h>

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    namespace fs = std::filesystem;
    auto root = fs::absolute(argv[1]).parent_path();
    while (root.has_relative_path() && !fs::exists(root / "Extensions")) root = root.parent_path();
    auto& registry = Core::ExtensionRegistry::Instance();
    auto* previous = std::cout.rdbuf(std::cerr.rdbuf());
    registry.Discover((root / "Extensions").string());
    if (!registry.LoadExtensionById("valvecore")) return 6;
    std::cout.rdbuf(previous);
    auto* library = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!library) { std::cerr << dlerror() << '\n'; return 3; }
    auto create = reinterpret_cast<IExtensionInterface*(*)()>(dlsym(library, "CreateModuleInstance"));
    auto destroy = reinterpret_cast<void(*)(IExtensionInterface*)>(dlsym(library, "DestroyModuleInstance"));
    if (!create || !destroy) return 4;
    auto* service = create();
    int status = 0;
    try {
        service->StartupModule();
        std::cout << "started" << std::endl;
        std::string line;
        std::getline(std::cin, line);
        service->ShutdownModule();
    } catch (const std::exception& e) { std::cerr << e.what() << '\n'; status = 5; }
    destroy(service);
    dlclose(library);
    return status;
}

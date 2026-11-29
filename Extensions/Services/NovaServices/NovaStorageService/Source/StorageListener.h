#pragma once

#if defined(__linux__)

#include <filesystem>
#include <memory>
#include <string>

namespace NovaStorage {

struct ListenerOptions {
    std::filesystem::path stateDirectory;
    std::filesystem::path authorityCredential;
    std::filesystem::path catalogCredential;
    std::string authorityOrigin;
    std::filesystem::path itemDefinitions;
    std::string cdnOrigin;
    std::string cdnEnvironment;
    std::string cdnDeployment;
    std::string bindAddress = "127.0.0.1";
    int port = 8075;
    bool allowPrivateBind = false;
    bool allowInternalHttp = false;
    std::string certificate;
    std::string privateKey;
};

class Listener {
public:
    explicit Listener(const ListenerOptions& options);
    ~Listener();
    bool Ready() const;

private:
    struct Runtime;
    std::unique_ptr<Runtime> runtime_;
};

} // namespace NovaStorage
#endif

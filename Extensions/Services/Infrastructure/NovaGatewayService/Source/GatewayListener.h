#pragma once

#include "httplib.h"

#include <memory>
#include <stdexcept>
#include <string>

namespace Gateway {

inline std::unique_ptr<httplib::Server> CreateListener(const std::string& certificateFile, const std::string& keyFile) {
    if (certificateFile.empty() && keyFile.empty()) return std::make_unique<httplib::Server>();
    if (certificateFile.empty() || keyFile.empty()) {
        throw std::runtime_error("Gateway TLS requires both a certificate chain and a private key.");
    }
    auto listener = std::make_unique<httplib::SSLServer>(certificateFile.c_str(), keyFile.c_str());
    if (!listener->is_valid()) throw std::runtime_error("Gateway TLS certificate or private key is unavailable or invalid.");
    return listener;
}

} // namespace Gateway

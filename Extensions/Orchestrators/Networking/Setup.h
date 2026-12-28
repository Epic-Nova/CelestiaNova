#pragma once
#ifndef _WIN32
#include "Utils/PrivateDirectory.h"
#include "json.hpp"
#include <arpa/inet.h>
#include <charconv>
#include <iostream>
#include <sstream>
#include <string>
#include <unistd.h>

namespace Networking {
// The questions change with depth. Both interactive and unattended runs emit
// the same ContentForge injection context. Never import another node's local
// identity, secrets, listen addresses, or generated output.
class Setup {
    using Json = nlohmann::json;
    unsigned level;
    Json previous = Json::object();
public:
    Json context;
    Setup(const std::string& id, const std::string& profile, const std::string& depth) {
        level = depth == "auto" ? 0 : depth == "minimal" ? 1 : depth == "normal" ? 2 : depth == "advanced" ? 3 : 4;
        if (level > 3) throw std::invalid_argument("Expected auto, minimal, normal or advanced.");
        context = {{"configurationDepth", depth}, {"contentId", id}, {"releaseId", profile}, {"action", "setup"},
                   {"public", Json::object()}, {"derived", Json::object()}, {"secretRefs", Json::object()}};
        if (auto* file = std::getenv("CELESTIA_SETUP_SOURCE"); file && *file) {
            const auto prior = Json::parse(Core::PrivateDirectory::Read(file, 65536), nullptr, false);
            if (!prior.is_object() || prior.value("contentId", "") != id || prior.value("action", "") != "setup" ||
                !prior.contains("public") || !prior.at("public").is_object())
                throw std::invalid_argument("Expected a matching reviewed setup context.");
            previous = prior.at("public");
        }
    }

    std::string Value(const char* key, const char* label, std::string fallback, unsigned minimum, bool reusable = false) {
        if (reusable && previous.contains(key)) fallback = previous.at(key).get<std::string>();
        const char* env = std::getenv(key);
        if (env && *env) fallback = env;
        const auto safe = [](const std::string& s) {
            return s.size() <= 253 && s.find_first_not_of(
                "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-./_+=:") == std::string::npos;
        };
        if (!safe(fallback)) throw std::invalid_argument(std::string("Invalid setup value for ") + key);
        if (level >= minimum && isatty(STDIN_FILENO)) {
            std::cerr << label << " [" << fallback << "] " << std::flush;
            std::string input;
            if (!std::getline(std::cin, input)) throw std::runtime_error("Setup cancelled.");
            if (!input.empty()) fallback = input;
        }
        if (!safe(fallback)) throw std::invalid_argument(std::string("Invalid setup answer for ") + key);
        context["public"][key] = fallback;
        return fallback;
    }

    unsigned Port(const char* key, const char* label, unsigned fallback, unsigned minimum, bool shared = false) {
        const auto input = Value(key, label, std::to_string(fallback), minimum, shared);
        unsigned value = 0;
        const auto result = std::from_chars(input.data(), input.data()+input.size(), value);
        if (result.ec != std::errc{} || result.ptr != input.data()+input.size() || !value || value > 65535)
            throw std::invalid_argument("Expected a valid port.");
        return value;
    }
    static void Label(const std::string& s) {
        if (s.empty() || s.size() > 24 || s.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789") != std::string::npos)
            throw std::invalid_argument("Expected a 1-24 character lowercase alphanumeric label.");
    }
    static void Host(const std::string& host) {
        if (host.empty() || host.back() == '.' || host.find('.') == std::string::npos ||
            host.find_first_of("abcdefghijklmnopqrstuvwxyz") == std::string::npos)
            throw std::invalid_argument("Expected a DNS endpoint.");
        std::istringstream labels(host);
        for (std::string label; std::getline(labels, label, '.');)
            if (label.empty() || label.size() > 63 || label.front() == '-' || label.back() == '-' ||
                label.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") != std::string::npos)
                throw std::invalid_argument("Invalid DNS endpoint label.");
    }
};
}
#endif

#pragma once

#include "ExtensionSpecific/ILocalIngressPolicy.h"
#include <algorithm>
#include <charconv>
#include <cctype>
#include <limits>
#include <string_view>

namespace LocalIngressRules {

inline bool StartsWith(const std::string& value, const std::string& prefix) { return value.compare(0, prefix.size(), prefix) == 0; }
inline bool EndsWith(const std::string& value, const std::string& suffix) { return value.size() >= suffix.size() && value.compare(value.size() - suffix.size(), suffix.size(), suffix) == 0; }

inline std::string Lower(std::string value) {
    std::transform(value.begin(), value.end(), value.begin(), [](unsigned char character) { return static_cast<char>(std::tolower(character)); });
    return value;
}

inline bool ParseLength(std::string_view value, std::size_t& result) {
    if (value.empty()) return false;
    const auto parsed = std::from_chars(value.data(), value.data() + value.size(), result);
    return parsed.ec == std::errc{} && parsed.ptr == value.data() + value.size();
}

inline int Hex(unsigned char character) {
    if (character >= '0' && character <= '9') return character - '0';
    if (character >= 'a' && character <= 'f') return character - 'a' + 10;
    if (character >= 'A' && character <= 'F') return character - 'A' + 10;
    return -1;
}

inline Core::LocalIngressDecision Evaluate(const Core::LocalIngressRequest& request) {
    const auto denied = [](int status, const char* reason) { return Core::LocalIngressDecision{false, status, reason}; };
    if (request.peerAddress != "127.0.0.1" && request.peerAddress != "::1") return denied(403, "loopback_required");
    if (request.method != "GET" && request.method != "HEAD" && request.method != "POST" && request.method != "PUT" &&
        request.method != "PATCH" && request.method != "DELETE" && request.method != "OPTIONS") return denied(405, "method_not_allowed");
    if (request.version != "HTTP/1.1" && request.version != "HTTP/1.0") return denied(400, "unsupported_http_version");
    if (request.target.empty() || request.target.front() != '/' || StartsWith(request.target, "//") || request.target.size() > 8192) return denied(400, "origin_relative_target_required");
    std::string decodedPath;
    const auto query = request.target.find('?');
    for (std::size_t index = 0; index < request.target.size(); ++index) {
        unsigned char character = static_cast<unsigned char>(request.target[index]);
        if (character <= 0x20 || character == 0x7f || character == '\\' || character == '#') return denied(400, "unsafe_target");
        if (character == '%') {
            if (index + 2 >= request.target.size()) return denied(400, "unsafe_target");
            const int high = Hex(request.target[index + 1]); const int low = Hex(request.target[index + 2]);
            if (high < 0 || low < 0) return denied(400, "unsafe_target");
            character = static_cast<unsigned char>(high * 16 + low);
            if (character < 0x20 || character == 0x7f || character == '\\') return denied(400, "unsafe_target");
            if (index < query && character == '%') return denied(400, "unsafe_target");
            if (index < query) decodedPath.push_back(static_cast<char>(character));
            index += 2;
        } else if (index < query) {
            decodedPath.push_back(static_cast<char>(character));
        }
    }
    if (StartsWith(decodedPath, "//") || decodedPath.find("/../") != std::string::npos || decodedPath.find("/./") != std::string::npos || EndsWith(decodedPath, "/..") || EndsWith(decodedPath, "/.")) return denied(400, "unsafe_target");
    if (request.headers.size() > 100) return denied(431, "too_many_headers");
    unsigned hosts = 0; unsigned lengths = 0; bool transferEncoding = false;
    std::size_t contentLength = 0;
    for (const auto& [rawName, value] : request.headers) {
        if (rawName.empty() || !std::all_of(rawName.begin(), rawName.end(), [](unsigned char character) {
            return std::isalnum(character) || std::string_view("!#$%&'*+-.^_`|~").find(static_cast<char>(character)) != std::string_view::npos;
        })) return denied(400, "invalid_header");
        if (std::any_of(value.begin(), value.end(), [](unsigned char character) { return character == 0x7f || (character < 0x20 && character != '\t'); })) return denied(400, "invalid_header");
        const std::string name = Lower(rawName);
        if (name == "host") {
            ++hosts;
            const auto host = Lower(value);
            if (host != "127.0.0.1" && host != "127.0.0.1:9081" && host != "localhost" && host != "localhost:9081" && host != "[::1]:9081") return denied(403, "local_host_required");
        } else if (name == "content-length") {
            ++lengths;
            if (!ParseLength(value, contentLength)) return denied(400, "invalid_content_length");
        } else if (name == "transfer-encoding") {
            transferEncoding = true;
        } else if (name == "upgrade" || (name == "connection" && Lower(value) != "close" && Lower(value) != "keep-alive")) {
            return denied(400, "unsupported_connection");
        } else if (name == "expect") {
            return denied(417, "expectation_not_supported");
        }
    }
    if (hosts != 1 || lengths > 1 || transferEncoding) return denied(400, "ambiguous_request_framing");
    if (request.bodyBytes > 1024 * 1024 || contentLength > 1024 * 1024) return denied(413, "request_body_too_large");
    if (request.bodyBytes != contentLength) return denied(400, "invalid_content_length");
    return {true, 200, "allowed"};
}

} // namespace LocalIngressRules

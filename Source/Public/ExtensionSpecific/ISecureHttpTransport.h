#pragma once

#include <cstddef>
#include <map>
#include <string>

namespace Core {

// Transient request material for privileged in-process callers. Transport
// implementations do not persist or log headers, especially Authorization.
struct SecureHttpsRequest {
    std::string url;
    std::string method;
    std::string body;
    std::map<std::string, std::string> headers;
    unsigned int timeoutMs = 10000;
    std::size_t maxResponseBytes = 65536;
};

struct SecureHttpsResponse {
    bool transportSucceeded = false;
    unsigned long statusCode = 0;
    std::string body;
    std::string error;
    std::string contentType;
    std::string publishedOperation;
};

inline bool IsSecureHttpMethod(const std::string& method) {
    return method == "GET" || method == "HEAD" || method == "POST" || method == "PUT" ||
           method == "PATCH" || method == "DELETE";
}

class ISecureHttpTransport {
public:
    virtual ~ISecureHttpTransport() = default;
    virtual SecureHttpsResponse PerformSecureHttps(const SecureHttpsRequest& request) = 0;
};

} // namespace Core

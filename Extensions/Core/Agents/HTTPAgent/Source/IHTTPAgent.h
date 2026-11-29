#pragma once

#include <string>
#include <map>
#include <functional>
#include <future>
#include "Core/ModuleAPI.h"
#include "ExtensionSpecific/IExtensionAgent.h"
#include "ExtensionSpecific/ISecureHttpTransport.h"

namespace Core {

/**
 * Interface for HTTP operations.
 */
class IHTTPAgent : public virtual IExtensionAgent {
public:
    virtual ~IHTTPAgent() = default;

    /**
     * Performs an HTTP GET request.
     */
    virtual std::string Get(const std::string& url, const std::map<std::string, std::string>& headers = {}) = 0;

    /**
     * Performs an HTTP POST request.
     */
    virtual std::string Post(const std::string& url, const std::string& body, const std::map<std::string, std::string>& headers = {}) = 0;

    /**
     * Downloads a file from a URL.
     */
    virtual bool DownloadFile(const std::string& url, const std::string& destinationPath) = 0;

    // Executes only HTTPS requests and returns immediately.  The callback is
    // invoked once for accepted work; draining rejects synchronously and a
    // stopped agent returns an empty ID without scheduling work. This is not a
    // generic curl bridge so bearer credentials cannot reach shell history.
    virtual std::string DispatchSecureHttpsAsync(const SecureHttpsRequest& request,
                                                 std::function<void(SecureHttpsResponse)> callback) = 0;

    // Keeps callback ownership in the transport extension.
    virtual std::future<SecureHttpsResponse> DispatchSecureHttpsFuture(const SecureHttpsRequest& request) = 0;
};

} // namespace Core

#include "../Source/LocalIngressRules.h"
#include <iostream>
#include <stdexcept>

int main() {
    Core::LocalIngressRequest request{"127.0.0.1", "GET", "/api/v1/authentication/bootstrap", "HTTP/1.1", {{"Host", "127.0.0.1:9081"}}, 0};
    unsigned checks = 0;
    const auto expect = [&checks](bool result) { ++checks; if (!result) throw std::runtime_error("Local ingress policy regression"); };
    expect(LocalIngressRules::Evaluate(request).allowed);
    for (const std::string method : {"CONNECT", "TRACE", "UNKNOWN"}) { auto candidate = request; candidate.method = method; expect(!LocalIngressRules::Evaluate(candidate).allowed); }
    for (const std::string path : {"http://example.invalid/", "//example.invalid/", "/../secret", "/%2e%2e/secret", "/%252e%252e/secret", "/bad%0d%0aheader", "/bad\\path", "/bad%5cpath"}) { auto candidate = request; candidate.target = path; expect(!LocalIngressRules::Evaluate(candidate).allowed); }
    { auto candidate = request; candidate.peerAddress = "192.0.2.1"; expect(!LocalIngressRules::Evaluate(candidate).allowed); }
    { auto candidate = request; candidate.headers = {{"Host", "example.invalid"}}; expect(!LocalIngressRules::Evaluate(candidate).allowed); }
    { auto candidate = request; candidate.headers.emplace_back("Content-Length", "0"); candidate.headers.emplace_back("Transfer-Encoding", "chunked"); expect(!LocalIngressRules::Evaluate(candidate).allowed); }
    { auto candidate = request; candidate.headers.emplace_back("Content-Length", "0"); candidate.headers.emplace_back("Content-Length", "0"); expect(!LocalIngressRules::Evaluate(candidate).allowed); }
    { auto candidate = request; candidate.headers.emplace_back("Content-Length", "-1"); expect(!LocalIngressRules::Evaluate(candidate).allowed); }
    { auto candidate = request; candidate.headers.emplace_back("Content-Length", "1048577"); candidate.bodyBytes = 1048577; expect(!LocalIngressRules::Evaluate(candidate).allowed); }
    { auto candidate = request; candidate.method = "POST"; candidate.headers.emplace_back("Content-Length", "2"); candidate.bodyBytes = 2; expect(LocalIngressRules::Evaluate(candidate).allowed); }
    { auto candidate = request; candidate.target = "/search?q=hello%20world"; expect(LocalIngressRules::Evaluate(candidate).allowed); }
    { auto candidate = request; candidate.headers.emplace_back("X-Test", "unsafe\r\nvalue"); expect(!LocalIngressRules::Evaluate(candidate).allowed); }
    std::cout << checks << " local ingress policy checks passed\n";
}

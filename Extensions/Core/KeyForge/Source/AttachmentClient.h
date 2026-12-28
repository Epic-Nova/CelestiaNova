#pragma once

#include <string>

namespace KeyForge {
// Only attachment payloads cross the extension boundary. The session and
// its authenticated origin are a single, protected KeyForge credential.
class IAttachmentClient {
public:
    virtual ~IAttachmentClient() = default;
    virtual std::string DnsAttachment(const std::string& action, const std::string& type,
                                      const std::string& body) const = 0;
};
} // namespace KeyForge

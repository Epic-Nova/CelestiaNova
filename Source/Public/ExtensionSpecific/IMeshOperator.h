#pragma once

#include "ExtensionSpecific/ISecureHttpTransport.h"
#include <cstdint>
#include <future>
#include <string>

namespace Core {

// A fixed RPC through the selected Gateway. Neither a URL nor arbitrary
// commands are accepted. A write requires a one-use Primary-issued ticket.
inline constexpr char MeshControlPath[] = "/gateway/v1/mesh/control";

struct MeshChange {
    std::string service, id, operation;
    std::uint64_t term = 0, revision = 0;
    int weight = 0;
};

class IMeshOperator {
public:
    virtual ~IMeshOperator() = default;
    virtual std::future<SecureHttpsResponse> ListMeshTargets(std::uint64_t session) = 0;
    virtual std::future<SecureHttpsResponse> ReviewMeshChange(std::uint64_t session, const MeshChange&) = 0;
    virtual std::future<SecureHttpsResponse> ConfirmMeshChange(std::uint64_t session, const std::string& ticket) = 0;
};

} // namespace Core

#pragma once

#include <memory>
#include <string>

namespace KeyForge { class ICertificateProvider; }

namespace Gateway {

class WorkloadGatewayRuntime {
public:
    virtual ~WorkloadGatewayRuntime() = default;
    virtual bool IsReady() const = 0;
};

std::unique_ptr<WorkloadGatewayRuntime> StartWorkloadGateway(const std::string& descriptorPath = {},
    KeyForge::ICertificateProvider* certificates = nullptr);

} // namespace Gateway

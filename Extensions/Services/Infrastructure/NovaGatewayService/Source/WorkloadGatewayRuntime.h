#pragma once

#include <memory>
#include <string>

namespace Gateway {

class WorkloadGatewayRuntime {
public:
    virtual ~WorkloadGatewayRuntime() = default;
    virtual bool IsReady() const = 0;
};

std::unique_ptr<WorkloadGatewayRuntime> StartWorkloadGateway(const std::string& descriptorPath = {});

} // namespace Gateway

#pragma once

#include <memory>

namespace KeyForge {

class WorkloadService {
public:
    static std::shared_ptr<WorkloadService> StartFromEnvironment();
    ~WorkloadService();
    bool IsRunning() const;

private:
    struct Implementation;
    explicit WorkloadService(std::unique_ptr<Implementation> implementation);
    std::unique_ptr<Implementation> Implementation_;
};

} // namespace KeyForge

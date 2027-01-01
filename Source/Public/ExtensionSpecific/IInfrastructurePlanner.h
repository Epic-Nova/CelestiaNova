#pragma once
#include <string>

namespace Core {
class IInfrastructurePlanner {
public:
    virtual ~IInfrastructurePlanner() = default;
    virtual std::string PreviewInfrastructurePlan(const std::string& workspace, const std::string& planFile,
                                                   const std::string& catalog) = 0;
    virtual std::string CreateInfrastructurePlan(const std::string& workspace, const std::string& planFile,
                                                 const std::string& catalog, const std::string& offerings) = 0;
};

// Optional interactive capability. Keep the existing plan-only ABI usable by
// older providers. The caller must release the terminal before running setup.
enum class OwnerAction { PrepareFiles, SetupServer, PinGit, ApplyUpdate };
enum class OwnerSetupResult { Completed, Cancelled, Failed };
class IOwnerServerSetup {
public:
    virtual ~IOwnerServerSetup() = default;
    virtual OwnerSetupResult RunOwnerAction(Core::OwnerAction action, const std::string& workspace, const std::string& planFile) = 0;
};
}

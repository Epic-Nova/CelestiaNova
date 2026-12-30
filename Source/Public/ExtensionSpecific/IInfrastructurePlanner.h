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
}

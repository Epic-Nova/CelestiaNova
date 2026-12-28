#pragma once

#include <string>

namespace PostgreSQL {

// This contract exposes only non-secret connection metadata. The workload
// obtains its application credential from KeyForge under its own identity.
struct Instance {
    std::string network;
    std::string host;
    std::string database;
    std::string user;
    std::string passwordReference;
};

class IPostgreSQLProvider {
public:
    virtual ~IPostgreSQLProvider() = default;
    virtual Instance PreparePostgreSQL(const std::string& name, bool start) = 0;
    virtual void StopPostgreSQL(const std::string& name) = 0;
};

} // namespace PostgreSQL

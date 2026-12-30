#pragma once
#ifdef __linux__
#include "json.hpp"
#include <functional>
#include <string>

namespace Stalwart {
using Credential = std::function<std::string(const std::string&)>;
nlohmann::json Manage(const std::string& flag, const std::string& value,
                      const std::string& schema, const Credential& credential,
                      const std::function<bool()>& local = {});
}
#endif

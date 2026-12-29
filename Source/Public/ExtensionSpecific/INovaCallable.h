#pragma once
#include <string>

// Explicitly registered operations only. The caller's identity is provided by
// the host bridge. Providers must still authorize each operation.
namespace Core {
struct INovaCallable {
    virtual ~INovaCallable() = default;
    virtual bool Invoke(const std::string& caller, const std::string& operation,
                        const std::string& input, std::string& output) = 0;
};
}

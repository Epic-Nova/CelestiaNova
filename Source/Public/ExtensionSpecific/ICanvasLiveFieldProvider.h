#pragma once
#include <string>
namespace Core {
// A render-time snapshot only: implementations must not perform network I/O.
class ICanvasLiveFieldProvider {
public:
    virtual ~ICanvasLiveFieldProvider() = default;
    virtual bool ReadCanvasLiveField(const std::string& key, std::string& value) const = 0;
};
}

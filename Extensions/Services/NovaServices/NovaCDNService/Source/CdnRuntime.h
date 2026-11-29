#pragma once

#include <memory>

namespace NovaCDN {

class CdnRuntime {
public:
    virtual ~CdnRuntime() = default;
    virtual bool IsReady() const = 0;
};

std::unique_ptr<CdnRuntime> StartCdnRuntime();

} // namespace NovaCDN

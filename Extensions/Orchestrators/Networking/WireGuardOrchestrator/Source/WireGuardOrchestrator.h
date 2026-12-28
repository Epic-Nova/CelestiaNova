#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"

#include "TunnelProvider.h"
#include <mutex>

class WireGuardOrchestratorModule : public IExtensionInterface,
                                    public Core::IExtensionCliProvider,
                                    public WireGuard::ITunnelProvider,
                                    public Core::INovaCapabilityProvider,
                                    public WireGuard::IAdditionalPeers {
public:
    WireGuardOrchestratorModule();
    ~WireGuardOrchestratorModule() override;

    WireGuard::Tunnel TunnelFor(const std::string& profile, bool prepare) override;
    std::vector<std::string> AdditionalPeerAddresses() const override;
    void StartupModule() override;
    void ShutdownModule() override;

    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;
    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;

private:
#ifndef _WIN32
    void ProbeInterface(const std::string& interface);
#endif
    mutable std::mutex healthMutex_;
    Core::NovaHealthSnapshot health_;
};

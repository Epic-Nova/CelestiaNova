#pragma once
// Shared module factory for Rust v2 services. No handler dispatches on the
// request path here. Native dependencies own their explicit operation sets.
#include "Core/ExtensionRegistry.h"
#include "Core/IExtensionInterface.h"
#include "Core/ModuleAPI.h"
#include "ExtensionSpecific/INovaCallable.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/IStatusSnapshotProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "json.hpp"
#include <algorithm>
#include <cstdlib>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <shared_mutex>
#include <stdexcept>
#include <utility>
#ifdef NOVA_RUST_CERTIFICATES
#include "CertificateProvider.h"
#endif
#ifdef NOVA_RUST_INGRESS
#include "ExtensionSpecific/ILocalIngressPolicy.h"
#endif

namespace NovaRust {
using Byte = std::uint8_t;
using Size = std::size_t;
using Count = std::ptrdiff_t;
using Callback = Count (*)(const Byte*, Size, const Byte*, Size, const Byte*, Size, Byte*, Size);
struct HostV2 {std::uint32_t version, size; Callback invoke;};
extern "C" {
    void* nova_rust_start_v2(const HostV2*);
    std::int32_t nova_rust_health_v1(const void*, Byte*, Size);
    Count nova_rust_call_v2(const void*,const Byte*,Size,const Byte*,Size,const Byte*,Size,Byte*,Size);
    void nova_rust_stop_v1(void*);
}
inline bool Permitted(const Core::ExtensionDescriptor& caller, const std::string& id) {
    const auto contains = [&](const auto& ids){return std::find(ids.begin(),ids.end(),id)!=ids.end();};
    return id != caller.id && (contains(caller.dependencies) || contains(caller.extensionDependencies));
}
template<typename Registration>
class Module final : public IExtensionInterface, public Core::INovaCapabilityProvider, public Core::INovaCallable {
    mutable std::shared_mutex mutex_;
    void* instance_ = nullptr;
    static Count Call(const Byte* dep,Size n,const Byte* operation,Size m,
                      const Byte* input,Size len,Byte* out,Size cap) noexcept {
        try {
            if (!dep || !operation || !input || !out || !n || !m || n>128 || m>128 || len>1048576 || cap>1048576) return -2;
            auto& registry = Core::ExtensionRegistry::Instance();
            const auto* descriptor = registry.GetExtensionDescriptor(Registration::id);
            if (!descriptor) return -1;
            const std::string id(reinterpret_cast<const char*>(dep), n);
            const std::string op(reinterpret_cast<const char*>(operation), m);
            const std::string payload(reinterpret_cast<const char*>(input), len);
            const auto copy = [&](const std::string& value) -> Count {
                if (value.size()>cap) return -3;
                std::memcpy(out,value.data(),value.size());
                return static_cast<Count>(value.size());
            };
            if (id=="self" && op=="descriptor.path.v1") return copy(registry.GetExtensionDescriptorPath(descriptor->id));
            if (!Permitted(*descriptor,id)) return -2;
            auto* target=registry.GetLoadedExtensionInstance(id);
            if (!target) return -1;
            if (op=="health.v1" || op=="capabilities.v1") {
                auto* provider=dynamic_cast<Core::INovaCapabilityProvider*>(target);
                if (!provider) return -1;
                if (op=="health.v1") return copy(provider->GetHealthSnapshot().status);
                auto c=provider->GetCapabilityDescriptor();
                return copy(nlohmann::json{{"id",c.providerId},{"capabilities",c.serviceCapabilities},
                    {"endpoints",c.healthEndpoints},{"telemetry",c.telemetryStreams}}.dump());
            }
            if (op=="status.snapshot.v1") {
                auto* provider=dynamic_cast<Core::IStatusSnapshotProvider*>(target);
                return provider ? copy(provider->BuildDaemonStatusJson()) : -1;
            }
            if (op=="cli.describe.v1") {
                auto* provider=dynamic_cast<Core::IExtensionCliProvider*>(target);
                if (!provider) return -1;
                auto result=nlohmann::json::array();
                for (const auto& a : provider->GetCliArgDescriptors()) {
                    result.push_back({{"flag",a.Flag},{"description",a.Description},{"requiresValue",a.RequiresValue}});
                }
                return copy(result.dump());
            }
#ifdef NOVA_RUST_CERTIFICATES
            if (id=="keyforge" && op=="certificate.ensure.v1") {
                auto* provider=dynamic_cast<KeyForge::ICertificateProvider*>(target);
                if (!provider) return -1;
                const auto request=nlohmann::json::parse(payload);
                const char* scope=std::getenv(Registration::scope);
                const char* host=std::getenv(Registration::host);
                if (!host || !scope || !*host || (std::strcmp(scope,"internal") && std::strcmp(scope,"public")) ||
                    request.at("scope")!=scope || request.at("hostname")!=host) return -2;
                const auto result=provider->EnsureCertificate(scope,host);
                return copy(nlohmann::json{{"chain",result.chain},{"key",result.key}}.dump());
            }
#endif
#ifdef NOVA_RUST_INGRESS
            if (id=="novafirewallservice" && op=="ingress.evaluate.v1") {
                auto* provider=dynamic_cast<Core::ILocalIngressPolicy*>(target);
                if (!provider || !provider->IsLocalIngressPolicyActive()) return -1;
                const auto request=nlohmann::json::parse(payload);
                Core::LocalIngressRequest r;
                request.at("peer").get_to(r.peerAddress);
                request.at("method").get_to(r.method);
                request.at("target").get_to(r.target);
                request.at("version").get_to(r.version);
                request.at("headers").get_to(r.headers);
                request.at("body_bytes").get_to(r.bodyBytes);
                const auto d=provider->EvaluateLocalIngress(r);
                return copy(nlohmann::json{{"allowed",d.allowed},{"status",d.statusCode},{"reason",d.reason}}.dump());
            }
#endif
            auto* callable=dynamic_cast<Core::INovaCallable*>(target);
            if (!callable) return -1;
            std::string output;
            return callable->Invoke(descriptor->id,op,payload,output) ? copy(output) : -2;
        } catch (...) { return -2; }
    }
public:
    ~Module() override {ShutdownModule();}
    void StartupModule() override {
        std::unique_lock lock(mutex_);
        const HostV2 api{2,sizeof(HostV2),Call};
        if (!instance_) instance_=nova_rust_start_v2(&api);
        if (!instance_) throw std::runtime_error("Rust extension could not start. Check configuration and dependencies.");
    }
    void ShutdownModule() override {
        std::unique_lock lock(mutex_);
        if(instance_) nova_rust_stop_v1(std::exchange(instance_,nullptr));
    }
    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override {return Registration::Describe();}
    Core::NovaHealthSnapshot GetHealthSnapshot() const override {
        std::shared_lock lock(mutex_);
        if (!instance_) return {"unknown","Inactive.",""};
        Byte message[1024]{};
        auto health=nova_rust_health_v1(instance_,message,sizeof(message));
        return {health==1?"healthy":(health==0?"degraded":"unhealthy"),reinterpret_cast<const char*>(message),""};
    }
    bool Invoke(const std::string& caller, const std::string& op,const std::string& input,std::string& output) override {
        std::shared_lock lock(mutex_);
        if (!instance_ || input.size()>1048576) return false;
        output.resize(1048576);
        const auto n=nova_rust_call_v2(instance_,reinterpret_cast<const Byte*>(caller.data()),caller.size(),
            reinterpret_cast<const Byte*>(op.data()),op.size(),reinterpret_cast<const Byte*>(input.data()),input.size(),
            reinterpret_cast<Byte*>(output.data()),output.size());
        if (n<0 || static_cast<Size>(n)>output.size()){output.clear();return false;}
        output.resize(static_cast<Size>(n));
        return true;
    }
};
}

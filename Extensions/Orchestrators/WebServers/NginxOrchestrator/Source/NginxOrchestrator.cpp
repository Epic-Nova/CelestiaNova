#include "NginxOrchestrator.h"

#include "Core/ExtensionRegistry.h"
#include "Core/ProgressTracker.h"
#include "CoreWebServerOrchestrator.h"
#include "json.hpp"

#include <filesystem>
#include <fstream>
#include <iostream>
#include <regex>
#include <stdexcept>

namespace {
using Json = nlohmann::json;
constexpr auto PlanFlag = "nginx-plan";

bool SafeHost(const std::string& value) {
    static const std::regex dns(R"([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*)");
    return value.size() <= 253 && std::regex_match(value, dns);
}

CoreWebServer::WebServerHostConfig ReadPlan(const std::string& path) {
    std::ifstream stream(std::filesystem::u8path(path), std::ios::binary);
    std::string bytes(4097, '\0');
    stream.read(bytes.data(), static_cast<std::streamsize>(bytes.size()));
    if (!stream.eof() || stream.bad() || stream.gcount() <= 0) throw std::runtime_error("Nginx plan file is unavailable or oversized.");
    bytes.resize(static_cast<std::size_t>(stream.gcount()));
    const auto plan = Json::parse(bytes, [](int depth, Json::parse_event_t, Json&) {
        if (depth > 3) throw std::invalid_argument("Invalid Nginx plan.");
        return true;
    });
    if (!plan.is_object() || plan.size() != 4 || plan.at("schema_version") != 1 ||
        !plan.at("upstream_port").is_number_unsigned()) throw std::invalid_argument("Invalid Nginx plan.");

    CoreWebServer::WebServerHostConfig config;
    config.domainName = plan.at("domain_name").get<std::string>();
    config.upstreamHost = plan.at("upstream_host").get<std::string>();
    const auto port = plan.at("upstream_port").get<std::uint64_t>();
    if (!SafeHost(config.domainName) || !SafeHost(config.upstreamHost) || port == 0 || port > 65535) {
        throw std::invalid_argument("Nginx plan requires valid DNS names and an upstream port.");
    }
    config.upstreamPort = static_cast<int>(port);
    config.enableSSL = false;
    return config;
}
} // namespace

NginxOrchestratorModule::NginxOrchestratorModule() = default;
NginxOrchestratorModule::~NginxOrchestratorModule() = default;
void NginxOrchestratorModule::StartupModule() {}
void NginxOrchestratorModule::ShutdownModule() {}

std::vector<Core::FExtensionCliArgDescriptor> NginxOrchestratorModule::GetCliArgDescriptors() const {
    return {{PlanFlag, "Render a plain HTTP reverse proxy from a bounded JSON plan.", true}};
}

void NginxOrchestratorModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    try {
        if (args.size() != 1 || args.front().Flag != PlanFlag) throw std::invalid_argument("Supply one Nginx plan file.");
        const auto configuration = ReadPlan(args.front().Value);
        const auto* renderer = dynamic_cast<CoreWebServer::ICoreWebServerOrchestrator*>(
            Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("corewebserverorchestrator"));
        if (!renderer) throw std::runtime_error("The web server renderer is unavailable.");
        std::cout << Json{{"status", "planned"}, {"configuration", renderer->GenerateVirtualHostConfig(configuration)}}.dump() << '\n';
        Core::ProgressTracker::Publish({"nginx-action", "nginxorchestrator", "Nginx plan rendered.", 100, false, false});
    } catch (const Json::exception&) {
        std::cout << Json{{"status", "failed"}, {"error", "Invalid Nginx plan."}}.dump() << '\n';
        Core::ProgressTracker::Publish({"nginx-action", "nginxorchestrator", "Nginx plan was rejected.", 100, false, true});
    } catch (const std::exception& error) {
        std::cout << Json{{"status", "failed"}, {"error", error.what()}}.dump() << '\n';
        Core::ProgressTracker::Publish({"nginx-action", "nginxorchestrator", "Nginx plan could not be rendered.", 100, false, true});
    }
}

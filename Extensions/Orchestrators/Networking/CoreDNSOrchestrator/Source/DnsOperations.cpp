#include "DnsSync.h"

#ifndef _WIN32
#include "../../Compose.h"
#include "Core/ExtensionRegistry.h"
#include "IPulseTelemetryProvider.h"
#include "DockerOrchestrator.h"

#include <cmath>
#include <map>
#include <sstream>

namespace NovaCoreDNS {
void BootstrapDocker() {
    auto* runtime = dynamic_cast<IDockerOrchestrator*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("dockerorchestrator"));
    if (!runtime || !runtime->BootstrapLocalRuntime().succeeded)
        throw std::runtime_error("DockerOrchestrator bootstrap failed. Check the installed service helper and Compose.");
}

// Generate a new example from the only public input: counts by record type.
// Never regex-rewrite free text, TLS material or an existing operator Corefile.
Json Sanitize(const Json& spec) {
    const std::string digest(64, '0');
    const std::map<std::string,std::string> values{
        {"A","192.0.2.1"}, {"AAAA","2001:db8::1"}, {"MX","10 mail.example.test"},
        {"SRV","10 5 443 service.example.test"}, {"TXT","example"}, {"CAA","0 issue example.test"},
        {"CNAME","alias.example.test"}, {"DNAME","target.example.test"}, {"NS","ns.example.test"},
        {"PTR","node.example.test"}, {"TLSA","3 1 1 " + digest}, {"DS","1 13 2 " + digest},
        {"SSHFP","4 2 " + digest}};
    auto zones = Json::array();
    for (const auto& zone : spec.at("zones")) {
        auto records = Json::array();
        for (const auto& rr : zone.at("records")) {
            const auto type = rr.at("type").get<std::string>();
            records.push_back({{"name", "record" + std::to_string(records.size()+1)},
                               {"type", type}, {"value", values.at(type)}});
        }
        zones.push_back({{"name", "zone" + std::to_string(zones.size()+1) + ".example.test"},
                         {"records", std::move(records)}});
    }
    const auto plan = ParsePlan(Json{{"schema_version",1}, {"bindAddress","127.0.0.1"},
        {"listenPort",10553}, {"zones",std::move(zones)}}.dump());
    auto bundle = RenderPlan(plan);
    bundle["specification"] = plan.specification;
    return bundle;
}

Json Telemetry(const Json& spec) {
    if (!spec.contains("telemetry")) throw std::runtime_error("Configure loopback telemetry first.");
    auto* pulse = dynamic_cast<PulseCore::IPulseTelemetryProvider*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("pulsecore"));
    if (!pulse) throw std::runtime_error("PulseCore is unavailable.");
    const auto fetch = [&](const char* port, const char* path) {
        const auto url = "http://127.0.0.1:" + spec.at("telemetry").at(port).dump() + path;
        Core::LocalProcess::Options options;
        options.outputLimit = 2 * 1024 * 1024;
        options.timeout = std::chrono::seconds(4);
        const auto result = Core::LocalProcess::Run("/usr/bin/curl", {"-q", "--noproxy", "*", "--max-time", "2",
            "--fail", "--silent", "--proto", "=http", url}, options);
        return (result.exitCode == 0 && result.error.empty()) ? result.output : std::string{};
    };
    const auto health = fetch("healthPort", "/health");
    const auto ready = fetch("readyPort", "/ready");
    std::istringstream input(fetch("metricsPort", "/metrics"));
    const std::map<std::string, std::string> counters{
        {"coredns_dns_requests_total","requests"}, {"coredns_dns_responses_total","responses"},
        {"coredns_panics_total","panics"}, {"coredns_reload_failed_total","reload_failures"},
        {"coredns_redis_cache_hits_total","redis_hits"}, {"coredns_redis_cache_get_errors_total","redis_read_errors"},
        {"coredns_redis_cache_set_errors_total","redis_write_errors"}};
    std::map<std::string,double> samples{{"healthy",health == "OK" || health == "OK\n"},
                                         {"ready",ready == "OK" || ready == "OK\n"}};
    for (std::string line; std::getline(input, line);) {
        const auto key = counters.find(line.substr(0, line.find_first_of("{ ")));
        if (key == counters.end()) continue;
        const auto split = line.rfind(' ');
        if (split == std::string::npos) continue;
        double value{};
        std::istringstream field(line.substr(split+1));
        if (field >> value && field.eof() && std::isfinite(value) && value >= 0) samples[key->second] += value;
    }
    samples["scrape_ok"] = samples.size() > 2;
    const auto now = std::chrono::time_point_cast<std::chrono::milliseconds>(std::chrono::system_clock::now());
    const auto source = "coredns-" + spec.at("listenPort").dump();
    for (const auto& [id, value] : samples)
        if (pulse->IngestTelemetry({source,id,PulseCore::MetricUnit::Count,value,now}) != PulseCore::IngestResult::Accepted)
            throw std::runtime_error("PulseCore rejected a DNS metric.");
    return {{"source",source}, {"samples",samples}};
}
} // namespace NovaCoreDNS
#endif

#include "KeyForge.h"

#include "Core/ExtensionRegistry.h"
#include "ExtensionSpecific/ISecureHttpTransport.h"
#include "json.hpp"

#include <cstdlib>
#include <stdexcept>

std::string KeyForgeModule::DnsAttachment(const std::string& action, const std::string& type,
                                           const std::string& body) const {
    using Json = nlohmann::json;
    const auto session = Json::parse(ReadSecret("keyforge://dns/attachment-session").value_or(""), nullptr, false);
    if (!session.is_object() || !session.contains("origin") || !session.at("origin").is_string() ||
        !session.contains("token") || !session.at("token").is_string())
        throw std::runtime_error("Missing or invalid KeyForge DNS attachment session.");
    const auto origin = session.at("origin").get<std::string>();
    const auto token = session.at("token").get<std::string>();
    const auto* localMode = std::getenv("CELESTIA_LOCAL_TEST_MODE");
    const bool local = localMode && std::string(localMode) == "1" && origin.rfind("http://127.0.0.1:", 0) == 0;
    if ((!local && origin.rfind("https://", 0) != 0) || origin.find_first_of("/?#@\\", local ? 7 : 8) != std::string::npos ||
        token.empty() || token.find_first_of(" \n\r\t") != std::string::npos || type.rfind("dns.zones.", 0) ||
        type.size() > 64 || type.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-.") != std::string::npos)
        throw std::invalid_argument("Invalid DNS attachment origin, session or type.");

    Core::SecureHttpsRequest request;
    request.maxResponseBytes = 1048576;
    request.url = origin + "/api/v1/attachable-data/";
    request.headers = {{"Accept", "application/json"}, {"Authorization", "Bearer " + token}};
    if (action == "lookup") {
        request.method = "GET";
        request.url += "lookup?AttachableDataName=" + type;
    } else {
        const auto data = Json::parse(body, nullptr, false);
        if (!data.is_object() || (action != "create-type" && action != "attach") ||
            !data.contains(action == "attach" ? "AttachedDataType" : "AttachableDataName") ||
            data.at(action == "attach" ? "AttachedDataType" : "AttachableDataName") != type)
            throw std::invalid_argument("Invalid DNS attachment action.");
        request.method = "POST";
        request.url += action;
        request.headers.emplace("Content-Type", "application/json");
        request.body = body;
    }
    auto* transport = dynamic_cast<Core::ISecureHttpTransport*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("novahttptransportservice"));
    if (!transport) throw std::runtime_error("Missing HTTPS transport.");
    const auto response = transport->PerformSecureHttps(request);
    if (!response.transportSucceeded || response.statusCode < 200 || response.statusCode >= 300)
        throw std::runtime_error("Auth API attachment request failed, status " + std::to_string(response.statusCode) + ".");
    return response.body;
}

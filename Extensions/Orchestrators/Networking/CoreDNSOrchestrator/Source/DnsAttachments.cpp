#include "DnsSync.h"

#ifndef _WIN32
#include "AttachmentClient.h"
#include "Core/ExtensionRegistry.h"
#include "Utils/PrivateDirectory.h"
#include <set>

namespace NovaCoreDNS {
namespace {
namespace Private = Core::PrivateDirectory;

void Require(bool condition) {
    if (!condition) throw std::invalid_argument("Invalid DNS attachment, permission or domain binding.");
}

Json Decode(const std::string& raw) {
    return Json::parse(raw, [](int depth, Json::parse_event_t, Json&) {
        Require(depth <= 12);
        return true;
    });
}

class Binding {
    std::string server, type;
    std::set<std::string> domains;
    KeyForge::IAttachmentClient* client;

    Json Request(const std::string& action, const Json& body = nullptr) const {
        return Decode(client->DnsAttachment(action, type, body.is_null() ? "" : body.dump()));
    }

    bool Matches(const Json& row) const {
        return row.at("AttachedOn") == "Server" && row.at("AttachedOnIdentifier") == server &&
               row.at("AttachedDataType") == type;
    }

    void CheckDefinition(const Json& definition) const {
        Require(definition.at("AttachableDataName") == type && definition.at("AttachableForType") == "Server" &&
                definition.at("AccessType") == "TrustedApplicationsOnly" &&
                definition.at("AuthenticationType") == "NoAuthenticationNeeded" &&
                definition.at("MultiFactorAuthenticationType") == "NoMultiFactorAuthenticationNeeded");
    }

public:
    Binding() {
        const auto* file = std::getenv("CELESTIA_DNS_BINDING");
        if (!file || !Path(file).is_absolute()) throw std::runtime_error("Configure CELESTIA_DNS_BINDING.");
        const auto config = Decode(Private::Read(file, 16384));
        const auto scope = config.at("scope").get<std::string>();
        Require(!scope.empty() && scope.size() <= 48 &&
                scope.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") == std::string::npos);
        type = "dns.zones." + scope;
        server = config.at("serverId").get<std::string>();
        Require(config.size() == 3 && !server.empty() && server.size() <= 36 &&
                server.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") == std::string::npos);
        Require(config.at("domains").is_array() && config.at("domains").size() <= 32);
        for (const auto& value : config.at("domains")) {
            const auto domain = value.get<std::string>();
            Require(!domain.empty() && domains.insert(domain).second);
        }
        client = dynamic_cast<KeyForge::IAttachmentClient*>(
            Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
        if (!client) throw std::runtime_error("Missing KeyForge attachment client.");
    }

    Json Identity() const {
        return {{"AttachedOn", "Server"}, {"AttachedOnIdentifier", server}, {"AttachedDataType", type}};
    }

    void Validate(const Plan& plan) const {
        for (const auto& zone : plan.zones)
            if (!domains.count(zone.name)) throw std::runtime_error("Zone outside the connected domain list.");
    }

    void Init() const {
        const auto result = Request("create-type", {
            {"AttachableDataName", type}, {"AttachableForType", {"Server"}},
            {"AuthenticationType", "NoAuthenticationNeeded"}, {"MultiFactorAuthenticationType", "NoMultiFactorAuthenticationNeeded"},
            {"AttachmentPossibility", {"InSettings"}}, {"ValueMatchType", "NoMatchType"},
            {"AccessType", "TrustedApplicationsOnly"}, {"MaxAllowedCharacters", 65535},
            {"bUseSafeList", false}, {"bIsUnique", false}, {"bCanHaveMultiple", false}
        });
        CheckDefinition(result.at("attachable_data"));
    }

    Json Lookup(bool forWrite) const {
        const auto response = Request("lookup");
        CheckDefinition(response.at("attachable_data"));
        Require(response.at("permissions").at("can_manage") == true);
        const auto& rows = response.at("attached_data");
        Require(rows.is_array());
        Json found = nullptr;
        for (const auto& row : rows) {
            if (!Matches(row)) continue;
            const auto payload = row.at("AttachedData").get<std::string>();
            Require(found.is_null() && payload.size() <= 65535);
            found = Decode(payload);
            Require(found.is_object() && found.size() == 3 && found.at("schema_version") == 1 &&
                    found.at("generation").is_number_unsigned() && found.at("generation") > 0 &&
                    found.at("generation") < 2147483647 && found.at("zones").is_array());
        }
        if (forWrite)
            Require(response.at("permissions").at(found.is_null() ? "can_attach" : "can_update_value") == true);
        return found;
    }

    void Publish(const Json& snapshot) const {
        auto body = Identity();
        const auto payload = snapshot.dump();
        if (payload.size() > 65535) throw std::runtime_error("Auth API attachment exceeds 65535 bytes.");
        body["AttachedData"] = payload;
        const auto result = Request("attach", body);
        Require(result.at("status") == "attached" && Matches(result.at("attached_data")) &&
                result.at("attached_data").at("AttachedData") == payload);
    }
};
} // namespace

// Called with the primary's writer lock. The Auth API upsert has no
// compare-and-swap operation, so the primary is the exclusive publisher.
Json Attachments(const Path& root, const std::string& action, const Plan* input,
                 std::optional<std::uint32_t> expected) {
    try {
        const Binding binding;
        const auto checkpoint = root / "attachment.json";
        const auto saved = std::filesystem::exists(checkpoint) ? Decode(Private::Read(checkpoint)) : Json::object();
        if (!saved.empty()) Require(saved.at("identity") == binding.Identity());
        if (action == "init") {
            if (!saved.empty()) throw std::runtime_error("Already bound. Use --coredns-sync refresh.");
            Show(root, "active");
            binding.Init();
            Private::Write(checkpoint, Json{{"identity", binding.Identity()}, {"generation", 0}}.dump());
            return {{"status", "initialized"}};
        }

        const auto current = Show(root, "active");
        auto spec = current.at("specification");
        auto remote = binding.Lookup(input != nullptr);
        auto generation = remote.is_null() ? 0u : remote.at("generation").get<std::uint32_t>();
        const auto previous = saved.value("generation", 0u);
        if (generation < previous || (generation && previous == generation && saved.at("zones") != remote.at("zones")))
            throw std::runtime_error("Stale or conflicting DNS attachment. Retaining local files.");
        if (input) {
            if (!expected || *expected != generation || generation >= 2147483646)
                throw std::runtime_error("The DNS attachment generation has changed.");
            auto candidate = spec;
            candidate["zones"] = input->specification.at("zones");
            if (candidate != input->specification)
                throw std::runtime_error("Publish only zones. Change local cache or limits separately with --coredns-apply.");
            binding.Validate(*input);
            remote = {{"schema_version", 1}, {"generation", ++generation}, {"zones", input->specification.at("zones")}};
            binding.Publish(remote);
        }
        if (!generation) {
            if (action == "show") return {{"generation", 0}, {"status", "uninitialized"}};
            throw std::runtime_error("No zone attachment for this server. Retaining local files.");
        }
        spec["zones"] = remote.at("zones");
        const auto checked = ParsePlan(spec.dump());
        binding.Validate(checked);
        if (action == "show") return remote;
        auto revision = current.at("revision").get<std::uint32_t>();
        const bool changed = spec != current.at("specification");
        try {
            if (changed) revision = Apply(root, checked, revision);
            Private::Write(checkpoint, Json{{"identity", binding.Identity()}, {"generation", generation},
                                           {"zones", spec.at("zones")}}.dump());
        } catch (const std::exception&) {
            throw std::runtime_error("Auth generation " + std::to_string(generation) +
                " exists but local activation was interrupted. Check --coredns-sync show, repair storage and run --coredns-sync refresh.");
        }
        return {{"status", changed ? "active" : "unchanged"}, {"generation", generation}, {"revision", revision}};
    } catch (const Json::exception&) {
        throw std::runtime_error("Malformed DNS attachment or binding.");
    }
}
} // namespace NovaCoreDNS
#endif

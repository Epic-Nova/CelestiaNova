#pragma once

#include "ExtensionSpecific/PublicApiCatalog.h"

#include <map>

namespace Gateway::HostableInfrastructure {

namespace Catalog = Core::PublicApiCatalog;
using Json = Catalog::Json;

inline constexpr auto Path = "/infrastructure/v1/catalog";
inline constexpr std::size_t MaximumRings = 8;
inline constexpr std::size_t MaximumOfferings = 32;
inline constexpr std::size_t MaximumRequirements = 8;
inline constexpr std::size_t MaximumGroups = 16;
inline constexpr std::size_t MaximumAlternatives = 8;

inline const std::string& OfferingId(const Json& input) {
    const auto& text = Catalog::Text(input, 48);
    const auto alphanumeric = [](char character) {
        return (character >= 'a' && character <= 'z') || (character >= '0' && character <= '9');
    };
    if (text.front() < 'a' || text.front() > 'z' || !alphanumeric(text.back()) ||
        !std::all_of(text.begin(), text.end(), [&](char c) { return alphanumeric(c) || c == '-'; })) {
        throw Catalog::InvalidCatalog();
    }
    return text;
}

inline std::size_t RingIndex(const Json& input, std::size_t limit) {
    if (!input.is_number_unsigned() || input.get<std::uint64_t>() >= limit) throw Catalog::InvalidCatalog();
    return input.get<std::size_t>();
}

inline void CheckRequirements(const Json& offerings, const std::map<std::string, const Json*>& byId) {
    std::set<std::string> resolved;
    for (;;) {
        const auto before = resolved.size();
        for (const auto& offering : offerings) {
            const auto& id = OfferingId(offering.at("id"));
            const auto& requirements = offering.at("requires");
            std::set<std::string> distinct;
            bool ready = true;
            for (const auto& requirement : requirements) {
                const auto& dependency = OfferingId(requirement);
                const auto match = byId.find(dependency);
                if (dependency == id || !distinct.insert(dependency).second || match == byId.end() ||
                    (offering.at("availability") == "local" && match->second->at("availability") != "local")) {
                    throw Catalog::InvalidCatalog();
                }
                if (resolved.count(dependency) == 0) ready = false;
            }
            if (ready) resolved.insert(id);
        }
        if (resolved.size() == offerings.size()) return;
        if (resolved.size() == before) throw Catalog::InvalidCatalog();
    }
}

inline void CheckMinimumGroups(const Json& groups, const std::map<std::string, const Json*>& byId) {
    if (!groups.is_array() || groups.empty() || groups.size() > MaximumGroups) throw Catalog::InvalidCatalog();
    std::set<std::string> groupIds;
    std::set<std::string> groupedOffers;
    std::set<std::string> defaultSelection;
    for (const auto& group : groups) {
        if (!group.is_object() || group.size() != 3 || !groupIds.insert(OfferingId(group.at("id"))).second) {
            throw Catalog::InvalidCatalog();
        }
        Catalog::Text(group.at("label"), 80);
        const auto& options = group.at("options");
        if (!options.is_array() || options.empty() || options.size() > MaximumAlternatives) throw Catalog::InvalidCatalog();
        for (const auto& option : options) {
            const auto& id = OfferingId(option);
            const auto offering = byId.find(id);
            if (offering == byId.end() || offering->second->at("availability") != "local" ||
                !groupedOffers.insert(id).second) throw Catalog::InvalidCatalog();
        }
        defaultSelection.insert(OfferingId(options.front()));
    }
    for (auto size = std::size_t{0}; size < defaultSelection.size();) {
        size = defaultSelection.size();
        for (const auto& id : defaultSelection) {
            for (const auto& dependency : byId.at(id)->at("requires")) defaultSelection.insert(OfferingId(dependency));
        }
    }
    for (const auto& group : groups) {
        const auto& options = group.at("options");
        if (std::count_if(options.begin(), options.end(), [&](const Json& option) {
            return defaultSelection.count(OfferingId(option)) != 0;
        }) != 1) throw Catalog::InvalidCatalog();
    }
}

inline std::string Serialize(const Json& manifest) {
    if (!manifest.is_object() || manifest.size() != 4 || !manifest.at("schema_version").is_number_integer() ||
        manifest.at("schema_version") != 2) throw Catalog::InvalidCatalog();
    const auto& rings = manifest.at("rings");
    const auto& offerings = manifest.at("offerings");
    const auto& minimumGroups = manifest.at("minimum_groups");
    if (!rings.is_array() || rings.empty() || rings.size() > MaximumRings || !offerings.is_array() || offerings.empty() ||
        offerings.size() > MaximumOfferings) throw Catalog::InvalidCatalog();
    for (std::size_t index = 0; index < rings.size(); ++index) {
        const auto& ring = rings.at(index);
        if (!ring.is_object() || ring.size() != 2 || RingIndex(ring.at("index"), rings.size()) != index) throw Catalog::InvalidCatalog();
        Catalog::Text(ring.at("label"), 80);
    }
    std::map<std::string, const Json*> byId;
    for (const auto& offering : offerings) {
        if (!offering.is_object() || offering.size() != 6) throw Catalog::InvalidCatalog();
        if (!byId.emplace(OfferingId(offering.at("id")), &offering).second) throw Catalog::InvalidCatalog();
        Catalog::Text(offering.at("label"), 80);
        Catalog::Text(offering.at("description"), 240);
        RingIndex(offering.at("ring"), rings.size());
        const auto& availability = Catalog::Text(offering.at("availability"), 8);
        const auto& requirements = offering.at("requires");
        if (!Catalog::IsOneOf(availability, {"local", "planning"}) || !requirements.is_array() ||
            requirements.size() > MaximumRequirements) throw Catalog::InvalidCatalog();
    }
    CheckRequirements(offerings, byId);
    CheckMinimumGroups(minimumGroups, byId);
    auto body = Json{{"schema_version", 2}, {"data", {
        {"rings", rings}, {"offerings", offerings}, {"minimum_groups", minimumGroups}}}}.dump();
    if (body.size() > Catalog::MaximumBytes) throw Catalog::InvalidCatalog();
    return body;
}

inline std::string Load(const std::string& descriptorPath) {
    try {
        const auto descriptor = Catalog::ReadDescriptor(std::filesystem::u8path(descriptorPath));
        if (!descriptor.is_null() && descriptor.at("id") == "novagatewayservice") {
            return Serialize(descriptor.at("optional").at("hostableInfrastructure"));
        }
    } catch (const Catalog::InvalidCatalog&) {
    } catch (const Json::exception&) {
    }
    return {};
}

} // namespace Gateway::HostableInfrastructure

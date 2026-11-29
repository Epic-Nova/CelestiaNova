#include "CdnIndex.h"

#include "ExtensionSpecific/PublicApiCatalog.h"
#include "RegistryArtifacts.h"

#include <algorithm>
#include <regex>
#include <stdexcept>
#include <tuple>
#include <utility>

namespace NovaCDN {
namespace {

using Json = nlohmann::json;
namespace Catalog = Core::PublicApiCatalog;

[[noreturn]] void InvalidSelection() { throw std::invalid_argument("Invalid CDN reference or version."); }
[[noreturn]] void InvalidIndex() { throw std::runtime_error("Invalid CDN publication index."); }

bool Consume(std::string_view& value, std::string_view prefix) {
    if (value.substr(0, prefix.size()) != prefix) return false;
    value.remove_prefix(prefix.size());
    return true;
}

std::pair<std::string_view, char> TakePart(std::string_view& value, std::string_view separators) {
    const auto end = value.find_first_of(separators);
    if (end == std::string_view::npos || end == 0) InvalidSelection();
    const auto part = value.substr(0, end);
    const auto separator = value[end];
    value.remove_prefix(end + 1);
    return {part, separator};
}

Visibility ParseVisibility(std::string_view value) {
    if (value == "Public") return Visibility::Public;
    if (value == "Protected") return Visibility::Protected;
    if (value == "Private") return Visibility::Private;
    InvalidSelection();
}

std::string Uuid(std::string_view input) {
    static const std::regex pattern(R"(^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$)");
    if (input.size() != 36 || !std::regex_match(input.begin(), input.end(), pattern)) InvalidSelection();
    std::string result(input);
    for (auto& c : result) if (c >= 'A' && c <= 'F') c = static_cast<char>(c + 'a' - 'A');
    return result;
}

std::string Profile(std::string_view input) {
    static const std::regex pattern(R"(^[0-7][0-9A-HJKMNP-TV-Z]{25}$)");
    if (input.size() != 26 || !std::regex_match(input.begin(), input.end(), pattern)) InvalidSelection();
    return std::string(input);
}

bool IsAssetPath(std::string_view value) {
    if (value.empty() || value.size() > 240) return false;
    while (true) {
        const auto slash = value.find('/');
        const auto component = value.substr(0, slash);
        if (component.empty() || component.front() == '.' ||
            std::any_of(component.begin(), component.end(), [](char c) {
                return !(Catalog::IsLetterOrDigit(c) || c == '-' || c == '_' || c == '.');
            })) return false;
        if (slash == std::string_view::npos) return true;
        value.remove_prefix(slash + 1);
    }
}

std::pair<std::string, Visibility> CanonicalReference(std::string_view value) {
    if (value.size() > 512 || !Consume(value, "cdn:")) InvalidSelection();
    std::string canonical = "cdn:";
    Visibility visibility;
    if (Consume(value, "Account/")) {
        canonical += "Account/" + Uuid(TakePart(value, "/").first) + "/:";
        if (!Consume(value, ":")) InvalidSelection();
        const auto label = TakePart(value, ":").first;
        visibility = ParseVisibility(label);
        if (!Consume(value, "Profile/")) InvalidSelection();
        const auto [id, separator] = TakePart(value, "/:");
        canonical += std::string(label) + ":Profile/" + Profile(id) + "/";
        if (separator == ':' || Consume(value, ":")) {
            if (!Consume(value, "Application/")) InvalidSelection();
            canonical += ":Application/" + Uuid(TakePart(value, "/").first) + "/";
        }
    } else {
        const auto [label, separator] = TakePart(value, "/:");
        visibility = ParseVisibility(label);
        canonical += label;
        if (separator == '/') {
            if (visibility == Visibility::Private) InvalidSelection();
            canonical += "/";
        } else if (Consume(value, "Account/")) {
            canonical += ":Account/" + Uuid(TakePart(value, "/").first) + "/";
            if (Consume(value, ":Application/")) canonical += ":Application/" + Uuid(TakePart(value, "/").first) + "/";
        } else if (Consume(value, "Application/")) {
            canonical += ":Application/" + Uuid(TakePart(value, "/").first) + "/";
        } else {
            InvalidSelection();
        }
    }
    if (!IsAssetPath(value)) InvalidSelection();
    canonical += value;
    return {std::move(canonical), visibility};
}

bool IsVersion(std::string_view value) {
    static const std::regex pattern(
        R"(^[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?(?:\+[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?$)");
    return value.size() <= 64 && std::regex_match(value.begin(), value.end(), pattern);
}

std::string Key(const Selection& selection) {
    return selection.reference + '\n' + selection.version + '\n' + selection.environment + '\n' + selection.deployment;
}

bool IsContentType(const std::string& value) {
    return Catalog::IsOneOf(value, {"application/octet-stream", "application/json", "application/zip",
        "application/x-tar", "text/plain", "image/avif", "image/gif", "image/jpeg", "image/png", "image/webp",
        "image/svg+xml", "audio/mpeg", "audio/ogg", "video/mp4", "video/webm"});
}

Json AssetMetadata(const PublishedAsset& asset) {
    const auto& selection = asset.selection;
    return {{"reference", selection.reference}, {"version", selection.version}, {"environment", selection.environment},
        {"deployment", selection.deployment}, {"sha256", asset.sha256}, {"size", asset.bytes}, {"content_type", asset.contentType}};
}

} // namespace

Selection ParseCdnSelection(const Json& request) {
    try {
        if (!request.is_object() || request.size() > 4) InvalidSelection();
        for (auto field = request.begin(); field != request.end(); ++field) {
            if (!Catalog::IsOneOf(field.key(), {"reference", "version", "environment", "deployment"})) InvalidSelection();
        }
        const auto [reference, visibility] = CanonicalReference(request.at("reference").get_ref<const std::string&>());
        const auto version = request.at("version").get<std::string>();
        auto environment = request.value("environment", std::string(Catalog::DefaultEnvironment));
        auto deployment = request.value("deployment", std::string(Catalog::DefaultDeployment));
        if (!IsVersion(version) || !Catalog::IsEnvironment(environment) || !Catalog::IsDeployment(deployment)) InvalidSelection();
        return {reference, visibility, version, std::move(environment), std::move(deployment)};
    } catch (const Json::exception&) {
        InvalidSelection();
    }
}

std::string_view VisibilityName(Visibility visibility) {
    switch (visibility) {
    case Visibility::Public: return "public";
    case Visibility::Protected: return "protected";
    case Visibility::Private: return "private";
    }
    throw std::logic_error("Unknown CDN visibility.");
}

Json DescribeAsset(const PublishedAsset& asset) {
    auto description = AssetMetadata(asset);
    description["schema_version"] = 1;
    description["visibility"] = VisibilityName(asset.selection.visibility);
    description["asset_path"] = "/v1/cdn/assets/" + asset.id;
    return description;
}

CdnIndex::CdnIndex(std::string_view publication) {
    try {
        const auto bounded = [](int depth, Json::parse_event_t, Json&) {
            if (depth > 4) InvalidIndex();
            return true;
        };
        const auto document = Json::parse(publication, bounded, false);
        if (!document.is_object() || document.size() != 2 ||
            !document.at("schema_version").is_number_integer() || document.at("schema_version") != 1) InvalidIndex();
        const auto& entries = document.at("assets");
        if (!entries.is_array() || entries.size() > 4096) InvalidIndex();
        for (const auto& entry : entries) {
            if (!entry.is_object() || entry.size() != 7 || !entry.at("size").is_number_unsigned()) InvalidIndex();
            auto selection = ParseCdnSelection({{"reference", entry.at("reference")}, {"version", entry.at("version")},
                {"environment", entry.at("environment")}, {"deployment", entry.at("deployment")}});
            auto digest = entry.at("sha256").get<std::string>();
            const auto bytes = entry.at("size").get<std::uint64_t>();
            auto contentType = entry.at("content_type").get<std::string>();
            if (!IsSha256(digest) || bytes > MaximumPublishedAssetBytes || !IsContentType(contentType)) InvalidIndex();
            const auto key = Key(selection);
            const auto id = Digest(key + '\n' + digest + '\n' + contentType);
            if (selection.visibility == Visibility::Public) publicIds_.push_back(id);
            if (!selections_.emplace(key, id).second ||
                !assets_.emplace(id, PublishedAsset{std::move(selection), id, std::move(digest), bytes,
                    std::move(contentType)}).second) InvalidIndex();
        }
    } catch (const Json::exception&) {
        InvalidIndex();
    } catch (const std::invalid_argument&) {
        InvalidIndex();
    }
    std::sort(publicIds_.begin(), publicIds_.end(), [this](const auto& lhs, const auto& rhs) {
        const auto& left = assets_.at(lhs).selection;
        const auto& right = assets_.at(rhs).selection;
        return std::tie(left.reference, left.version, left.environment, left.deployment)
            < std::tie(right.reference, right.version, right.environment, right.deployment);
    });
}

const PublishedAsset* CdnIndex::Find(const Selection& selection) const {
    const auto match = selections_.find(Key(selection));
    return match == selections_.end() ? nullptr : FindId(match->second);
}

const PublishedAsset* CdnIndex::FindId(const std::string& id) const {
    const auto match = assets_.find(id);
    return match == assets_.end() ? nullptr : &match->second;
}

Json CdnIndex::ListPublic(const PublicAssetQuery& query) const {
    auto entries = Json::array();
    std::size_t total = 0;
    const auto offset = (query.page - 1) * query.perPage;
    for (const auto& id : publicIds_) {
        const auto& asset = assets_.at(id);
        const auto& selection = asset.selection;
        if (selection.environment != query.environment || selection.deployment != query.deployment) continue;
        if (selection.reference.find(query.query) == std::string::npos) continue;
        if (total++ >= offset && entries.size() < query.perPage) entries.push_back(AssetMetadata(asset));
    }
    return {{"data", std::move(entries)}, {"pagination", {{"page", query.page}, {"per_page", query.perPage}, {"total", total}}}};
}

} // namespace NovaCDN

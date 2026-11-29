#include "PublishedAuthRoute.h"

#include <algorithm>
#include <set>
#include <utility>

namespace Gateway::PublishedAuth {
namespace {

namespace Catalog = Core::PublicApiCatalog;

bool SafeSegmentChar(char c) {
    return Catalog::IsLetterOrDigit(c) || c == '_' || c == '-' || c == '.' || c == ':';
}

bool SafeSegment(std::string_view value) {
    return !value.empty() && value.size() <= 255 && value.front() != '.' &&
        std::all_of(value.begin(), value.end(), SafeSegmentChar);
}

std::vector<std::string_view> Segments(std::string_view suffix) {
    std::vector<std::string_view> segments;
    if (suffix.empty() || suffix.back() == '/') return segments;
    while (!suffix.empty()) {
        const auto slash = suffix.find('/');
        const auto part = suffix.substr(0, slash);
        if (part.empty() || segments.size() == 12) return {};
        segments.push_back(part);
        if (slash == std::string_view::npos) break;
        suffix.remove_prefix(slash + 1);
    }
    return segments;
}

bool Placeholder(std::string_view value) {
    if (value.size() < 3 || value.size() > 66 || value.front() != '{' || value.back() != '}') return false;
    value.remove_prefix(1);
    value.remove_suffix(1);
    return Catalog::IsLetterOrDigit(value.front()) &&
        std::all_of(value.begin(), value.end(), [](char c) { return Catalog::IsLetterOrDigit(c) || c == '_'; });
}

bool IsReserved(std::string_view first) {
    std::string lower(first);
    for (auto& c : lower) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c + 'a' - 'A');
    }
    return lower == "internal" || lower == "discovery" || lower == "oauth";
}

bool SafeQuery(std::string_view query) {
    const auto hex = [](char c) {
        return (c >= '0' && c <= '9') || (c >= 'A' && c <= 'F') || (c >= 'a' && c <= 'f');
    };
    for (std::size_t i = 0; i < query.size(); ++i) {
        const auto c = static_cast<unsigned char>(query[i]);
        if (c <= 32 || c >= 127 || c == '#' || c == '\\') return false;
        if (c != '%') continue;
        if (query.size() - i < 3 || !hex(query[i + 1]) || !hex(query[i + 2])) return false;
        i += 2;
    }
    return true;
}

std::string_view TemplateSuffix(std::string_view path) {
    if (path.rfind(ExternalPrefix, 0) == 0) return path.substr(ExternalPrefix.size());
    if (path.rfind(InternalPrefix, 0) == 0) return path.substr(InternalPrefix.size());
    return {};
}

} // namespace

bool IsPublishedTemplate(std::string_view path) {
    const auto parts = Segments(TemplateSuffix(path));
    if (parts.empty() || !SafeSegment(parts.front()) || IsReserved(parts.front())) return false;
    std::set<std::string_view> parameters;
    for (const auto part : parts) {
        if (SafeSegment(part)) continue;
        if (!Placeholder(part) || !parameters.insert(part).second) return false;
    }
    return true;
}

std::optional<Target> ParseTarget(std::string_view raw, std::string_view decodedPath) {
    if (raw.size() > 4096 || raw.rfind(ExternalPrefix, 0) != 0) return std::nullopt;
    const auto query = raw.find('?');
    const auto path = raw.substr(0, query);
    if (path != decodedPath || path.size() > 1024 ||
        (query != std::string_view::npos && !SafeQuery(raw.substr(query + 1)))) return std::nullopt;
    const auto suffix = path.substr(ExternalPrefix.size());
    const auto segments = Segments(suffix);
    if (segments.empty() || IsReserved(segments.front()) ||
        !std::all_of(segments.begin(), segments.end(), SafeSegment)) return std::nullopt;
    return Target{std::string(path), std::string(InternalPrefix) + std::string(raw.substr(ExternalPrefix.size()))};
}

Match Resolve(const Catalog::Json& endpoints, std::string_view method, std::string_view path) {
    if (path.rfind(ExternalPrefix, 0) != 0) return {};
    const auto target = Segments(path.substr(ExternalPrefix.size()));
    Match match;
    if (target.empty()) return match;
    std::optional<std::size_t> best;
    std::set<std::string> allowed;
    for (const auto& endpoint : endpoints) {
        const auto& pathTemplate = endpoint.at("path").get_ref<const std::string&>();
        if (!IsPublishedTemplate(pathTemplate)) continue;
        const auto parts = Segments(TemplateSuffix(pathTemplate));
        if (target.size() != parts.size()) continue;
        std::size_t literals = 0;
        bool matches = true;
        for (std::size_t i = 0; i < parts.size(); ++i) {
            if (Placeholder(parts[i])) continue;
            if (parts[i] != target[i]) { matches = false; break; }
            ++literals;
        }
        if (!matches) continue;
        const auto& declaredMethod = endpoint.at("method").get_ref<const std::string&>();
        allowed.insert(declaredMethod);
        if (declaredMethod != method || (best && *best > literals)) continue;
        if (best && *best == literals) {
            match.endpoint = nullptr;
        } else {
            match.endpoint = &endpoint;
            best = literals;
        }
    }
    match.methods.assign(allowed.begin(), allowed.end());
    return match;
}

} // namespace Gateway::PublishedAuth

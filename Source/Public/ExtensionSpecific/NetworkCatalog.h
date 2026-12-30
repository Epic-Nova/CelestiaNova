#pragma once

#include <algorithm>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <memory>
#include <openssl/evp.h>
#include <filesystem>
#include <fstream>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include "json.hpp"

namespace Core {

struct NetworkEndpoint {
    std::string id;
    std::string label;
    std::string gateway;
};

// The catalogue selects an origin, never an identity or authorization grant.
// Keep the exact same matching rules on selection and credential restore.
inline bool NetworkOriginAllowed(std::string_view origin, bool local) {
    if (origin.size() > 267 || origin.substr(0, 8) != "https://") return false;
    auto host = origin.substr(8);
    const auto colon = host.find(':');
    if (colon != std::string_view::npos) {
        const auto port = host.substr(colon + 1);
        if (port.empty() || port.front() == '0') return false;
        unsigned value = 0;
        const auto parsed = std::from_chars(port.data(), port.data() + port.size(), value);
        if (parsed.ec != std::errc{} || parsed.ptr != port.data() + port.size() || value > 65535) return false;
        host = host.substr(0, colon);
    }
    if (local) return host == "localhost" || host == "127.0.0.1";
    if (host.size() > 253 || host.find('.') == std::string_view::npos || host.back() == '.') return false;
    while (!host.empty()) {
        const auto separator = host.find('.');
        const auto label = host.substr(0, separator);
        if (label.empty() || label.size() > 63 || label.front() == '-' || label.back() == '-' ||
            label.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") != std::string_view::npos) return false;
        if (separator == std::string_view::npos)
            return label != "localhost" && label.find_first_not_of("abcdefghijklmnopqrstuvwxyz") == std::string_view::npos;
        host.remove_prefix(separator + 1);
    }
    return false;
}

namespace NetworkDirectory {
namespace fs = std::filesystem;
using Json = nlohmann::json;

inline void check(bool valid) {
    if (!valid) throw std::invalid_argument("Invalid or untrusted network catalogue.");
}

inline std::int64_t Now() {
    return std::chrono::duration_cast<std::chrono::seconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
}

// Reject duplicate object members, including escaped variants, before
// interpreting a signed document. Depth and byte limits apply to all inputs.
inline Json Parse(const std::string& bytes) {
    check(!bytes.empty() && bytes.size() <= 65536);
    std::vector<std::set<std::string>> fields;
    return Json::parse(bytes, [&](int depth, Json::parse_event_t event, Json& value) {
        check(depth <= 8);
        if (event == Json::parse_event_t::object_start) fields.emplace_back();
        if (event == Json::parse_event_t::key)
            check(!fields.empty() && fields.back().insert(value.get<std::string>()).second);
        if (event == Json::parse_event_t::object_end) fields.pop_back();
        return true;
    });
}

inline Json Read(const fs::path& path) {
    check(fs::is_regular_file(fs::symlink_status(path)) && fs::file_size(path) <= 65536);
    std::ifstream input(path, std::ios::binary);
    std::string bytes(65537, ' ');
    input.read(bytes.data(), static_cast<std::streamsize>(bytes.size()));
    bytes.resize(static_cast<std::size_t>(input.gcount()));
    return Parse(bytes);
}

inline std::string LabelKey(std::string label) {
    for (char& ch : label) if (ch >= 'A' && ch <= 'Z') ch += 'a' - 'A';
    return label;
}

inline std::string OriginKey(const std::string& value) {
    return value.size() >= 4 && value.compare(value.size() - 4, 4, ":443") == 0
        ? value.substr(0, value.size() - 4) : value;
}

inline void Append(std::vector<NetworkEndpoint>& entries, const Json& networks) {
    check(networks.is_array() && networks.size() <= 32);
    std::set<std::string> ids, origins, labels;
    for (const auto& entry : entries) {
        ids.insert(entry.id);
        origins.insert(OriginKey(entry.gateway));
        labels.insert(LabelKey(entry.label));
    }
    for (const auto& row : networks) {
        check(row.is_object() && row.size() == 4 && row.at("party") == "second");
        NetworkEndpoint entry{row.at("id").get<std::string>(), row.at("label").get<std::string>(),
                              row.at("gateway").get<std::string>()};
        check(!entry.id.empty() && entry.id.size() <= 63 && entry.id.front() != '-' && entry.id.back() != '-'
              && entry.id.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") == std::string::npos
              && !entry.label.empty() && entry.label.size() <= 64 && entry.label.front() != ' ' && entry.label.back() != ' '
              && entry.label.find_first_of("\x1b\x7f") == std::string::npos
              && std::none_of(entry.label.begin(), entry.label.end(), [](unsigned char ch) { return ch < 32 || ch >= 127; })
              && NetworkOriginAllowed(entry.gateway, false) && ids.insert(entry.id).second
              && origins.insert(OriginKey(entry.gateway)).second && labels.insert(LabelKey(entry.label)).second);
        entries.push_back(std::move(entry));
    }
}

inline std::vector<NetworkEndpoint> Static(const fs::path& path) {
    std::vector<NetworkEndpoint> entries{
        {"epic-nova", "Epic Nova", "https://gateway.api.epicnova.net"},
        {"local-dev", "Local development", "https://localhost:8443"}
    };
    if (!fs::exists(path)) return entries;
    const auto data = Read(path);
    check(data.is_object() && data.at("schema_version").is_number_integer() && data.at("schema_version") == 1
          && data.size() == (data.contains("local_dev_gateway") ? 3u : 2u));
    if (data.contains("local_dev_gateway")) {
        entries[1].gateway = data.at("local_dev_gateway").get<std::string>();
        check(NetworkOriginAllowed(entries[1].gateway, true));
    }
    Append(entries, data.at("networks"));
    return entries;
}

inline std::vector<unsigned char> Hex(const Json& value, std::size_t count) {
    const auto& hex = value.get_ref<const std::string&>();
    check(hex.size() == count * 2 && hex.find_first_not_of("0123456789abcdef") == std::string::npos);
    std::vector<unsigned char> bytes(count);
    for (std::size_t i = 0; i < count; ++i) {
        const auto* start = hex.data() + i * 2;
        check(std::from_chars(start, start + 2, bytes[i], 16).ec == std::errc{});
    }
    return bytes;
}

struct Anchor {
    std::string origin;
    std::vector<unsigned char> key;
    std::uint64_t minimum;
};

inline fs::path PinPath(const fs::path& path) { return path.parent_path() / "network-directory.json"; }
inline fs::path CachePath(const fs::path& path) {
    return path.parent_path().parent_path() / "Runtime/network-directory/catalogue.json";
}

inline Anchor Trust(const fs::path& path) {
    const auto pin = Read(PinPath(path));
    check(pin.is_object() && pin.size() == 4 && pin.at("schema_version").is_number_unsigned() &&
          pin.at("schema_version") == 1 && pin.at("minimum_revision").is_number_unsigned());
    Anchor anchor{pin.at("origin").get<std::string>(), Hex(pin.at("public_key"), 32),
                  pin.at("minimum_revision").get<std::uint64_t>()};
    // An operator can run a pinned directory on loopback. Gateways
    // published by that directory still require a non-loopback DNS name.
    check(anchor.minimum > 0 && (NetworkOriginAllowed(anchor.origin, false) || NetworkOriginAllowed(anchor.origin, true)));
    return anchor;
}

struct Snapshot {
    std::uint64_t revision;
    std::int64_t expires;
    Json networks;
};

// Verify the exact bytes with the operator's pinned Ed25519 key. The only
// caller allowed to read expired revisions is the rollback guard on refresh.
inline Snapshot Verify(const Json& envelope, const Anchor& anchor, std::int64_t now, bool history = false) {
    check(envelope.is_object() && envelope.size() == 2);
    const auto& payload = envelope.at("payload").get_ref<const std::string&>();
    const auto signature = Hex(envelope.at("signature"), 64);
    const std::string message = "CelestiaNova networks v1\n" + payload;
    std::unique_ptr<EVP_PKEY, decltype(&EVP_PKEY_free)> key(
        EVP_PKEY_new_raw_public_key(EVP_PKEY_ED25519, nullptr, anchor.key.data(), anchor.key.size()), EVP_PKEY_free);
    std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> context(EVP_MD_CTX_new(), EVP_MD_CTX_free);
    check(key && context && EVP_DigestVerifyInit(context.get(), nullptr, nullptr, nullptr, key.get()) == 1 &&
          EVP_DigestVerify(context.get(), signature.data(), signature.size(),
                           reinterpret_cast<const unsigned char*>(message.data()), message.size()) == 1);
    const auto data = Parse(payload);
    check(data.is_object() && data.size() == 6 && data.at("schema_version").is_number_unsigned() &&
          data.at("schema_version") == 1 && data.at("origin") == anchor.origin &&
          data.at("revision").is_number_unsigned() && data.at("issued_at").is_number_unsigned() &&
          data.at("expires_at").is_number_unsigned());
    const auto issued = data.at("issued_at").get<std::int64_t>();
    const auto expires = data.at("expires_at").get<std::int64_t>();
    const auto revision = data.at("revision").get<std::uint64_t>();
    check(issued > 0 && issued <= now + 30 && expires > issued && expires - issued <= 86400 &&
          revision > 0 && (history || (revision >= anchor.minimum && now < expires)));
    return {revision, expires, data.at("networks")};
}

} // namespace NetworkDirectory

// Login and restore never fetch network data. Recheck the signature, expiry
// and origin binding on every read. An invalid cache authorizes no partner.
inline std::vector<NetworkEndpoint> LoadNetworkCatalog(const std::filesystem::path& path = "Configs/networks.json") {
    namespace Dir = NetworkDirectory;
    auto entries = Dir::Static(path);
    if (!std::filesystem::exists(Dir::PinPath(path))) return entries;
    const auto anchor = Dir::Trust(path);
    try {
        const auto snapshot = Dir::Verify(Dir::Read(Dir::CachePath(path)), anchor, Dir::Now());
        auto combined = entries;
        Dir::Append(combined, snapshot.networks);
        return combined;
    } catch (const std::exception&) {
        return entries;
    }
}

} // namespace Core

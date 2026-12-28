#include "ProtectedDownload.h"
#ifndef _WIN32
#include "CertificateStore.h"
#include "WorkloadCrypto.h"
#include "Utils/PrivateDirectory.h"
#include <algorithm>
#include <ctime>
#include <sstream>
#include <openssl/crypto.h>

namespace KeyForge {
namespace {
namespace Private = Core::PrivateDirectory;
namespace fs = std::filesystem;
using namespace Workload;
void Require(bool condition) {
    if (!condition) throw std::runtime_error("Download denied.");
}
struct Sensitive {
    std::string data;
    ~Sensitive() { OPENSSL_cleanse(data.data(), data.size()); }
};
bool Identifier(const std::string& id) {
    return !id.empty() && id.size() <= 96 &&
        id.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-") == std::string::npos;
}
Json Document(const std::string& encoded) {
    auto parsed = Json::parse(encoded, [](int depth, Json::parse_event_t, Json&) {
        Require(depth <= 8);
        return true;
    });
    Require(parsed.is_object());
    return parsed;
}
std::string ClientPublicKey(const std::string& encoded) {
    Sensitive raw{std::string(33, 0)};
    Require(EVP_DecodeBlock(reinterpret_cast<unsigned char*>(raw.data.data()),
                            reinterpret_cast<const unsigned char*>(encoded.data()), 44) == 33);
    Key key(EVP_PKEY_new_raw_private_key(EVP_PKEY_X25519, nullptr,
        reinterpret_cast<const unsigned char*>(raw.data.data()), 32), EVP_PKEY_free);
    std::array<unsigned char, 32> pub{};
    std::array<unsigned char, 45> text{};
    size_t size = pub.size();
    Require(key && EVP_PKEY_get_raw_public_key(key.get(), pub.data(), &size) == 1 && size == pub.size() &&
            EVP_EncodeBlock(text.data(), pub.data(), pub.size()) == 44);
    return std::string(reinterpret_cast<const char*>(text.data()), 44);
}

void CheckProfile(const std::string& input, const Json& resource) {
    // Approved client config only. wg-quick hooks must never reach an importer.
    Require(input.find('\0') == std::string::npos && input.size() <= 16384);
    std::istringstream lines(input);
    unsigned section = 0;
    Json fields = Json::object();
    for (std::string line; std::getline(lines, line);) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;
        if (line == "[Interface]") { Require(section == 0); ++section; continue; }
        if (line == "[Peer]") { Require(section == 1); ++section; continue; }
        const auto sep = line.find(" = ");
        Require(sep != std::string::npos);
        const auto field = line.substr(0, sep);
        const auto value = line.substr(sep+3);
        Require((section == 1 && (field == "Address" || field == "PrivateKey" || field == "DNS" || field == "MTU")) ||
                (section == 2 && (field == "PublicKey" || field == "PresharedKey" || field == "AllowedIPs" ||
                                  field == "Endpoint" || field == "PersistentKeepalive")));
        Require(!fields.contains(field) && !value.empty() &&
            value.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-+:,/=[] ") == std::string::npos);
        if (field == "AllowedIPs") Require(value.find("/0") == std::string::npos);
        if (field.find("Key") != std::string::npos) {
            Require(value.size() == 44 && value.back() == '=' &&
                value.substr(0,43).find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+/") ==
                std::string::npos);
        }
        // Bind routes, peer and device address to the reviewed policy, including optional DNS.
        if (field == "PrivateKey") Require(ClientPublicKey(value) == resource.at("clientPublicKey"));
        if (field == "Address") Require(value == resource.at("address"));
        if (field == "Endpoint") Require(value == resource.at("endpoint"));
        if (field == "PublicKey") Require(value == resource.at("peerPublicKey"));
        if (field == "AllowedIPs") Require(value == resource.at("allowedIPs"));
        if (field == "DNS") Require(value == resource.at("dns"));
        fields[field] = true;
    }
    Require(fields.contains("DNS") == resource.contains("dns"));
    for (const auto* field : {"Address","PrivateKey","PublicKey","AllowedIPs","Endpoint"}) Require(fields.contains(field));
}

std::int64_t Timestamp(const Json& claims, const char* field) {
    const auto& number = claims.at(field);
    Require(number.is_number_integer() && number >= 0 && number <= 9007199254740991LL);
    return number.get<std::int64_t>();
}

// The dedicated issuer attests to the second factor. Recheck the separate,
// operator-owned network policy even on a correctly signed, unexpired grant.
Json Verify(const Json& policy, const Json& request, const Json& resource) {
    const auto ticket = request.at("grant").get<std::string>();
    const auto parts = SplitCompact(ticket, 3);
    const auto header = Document(DecodeBase64Url(parts[0]));
    const auto& jwk = policy.at("jwk");
    Require(header.size() == 3 && header.at("alg") == "PS512" && header.at("typ") == "keyforge-download+jwt" &&
            header.at("kid") == jwk.at("kid"));
    const auto signingKey = ImportPublicJwk(jwk);
    Require(VerifyPs512(signingKey.get(), ticket.substr(0, parts[0].size()+1+parts[1].size()), DecodeBase64Url(parts[2])));
    const auto grant = Document(DecodeBase64Url(parts[1]));
    const auto issued = Timestamp(grant,"iat"), expires = Timestamp(grant,"exp"), mfa = Timestamp(grant,"mfa_at");
    const auto now = std::time(nullptr);
    Require(mfa <= issued && issued <= now && now < expires && expires - mfa <= 60 &&
            grant.at("iss") == policy.at("issuer") && grant.at("aud") == "keyforge-download" &&
            grant.at("action") == "download" && grant.at("amr") == "totp" &&
            grant.at("resource") == request.at("resource") && grant.at("revision") == resource.at("revision") &&
            grant.at("network") == resource.at("network") && grant.at("sub") == request.at("account") &&
            grant.at("sid") == request.at("session") && Identifier(grant.at("sid")) &&
            Identifier(grant.at("jti")) && grant.at("jti").get<std::string>().size() >= 16);
    const auto subject = grant.at("sub").get<std::string>();
    const auto network = grant.at("network").get<std::string>();
    Require(Identifier(subject) && Identifier(network));
    const auto& memberships = policy.at("networks").at(network).at(subject);
    const auto role = grant.at("role").get<std::string>();
    Require(Identifier(role) && memberships.is_array() &&
            std::find(memberships.begin(), memberships.end(), role) != memberships.end());
    if (resource.at("kind") == "server-certificate") {
        Require(role == "network-admin");
    } else {
        const auto& roles = resource.at("roles");
        Require(resource.at("kind") == "wireguard" && roles.is_array() &&
                std::find(roles.begin(), roles.end(), role) != roles.end() &&
                grant.at("device") == request.at("device") && Identifier(grant.at("device")));
    }
    return grant;
}

void Consume(const fs::path& directory, const Json& grant) {
    const auto path = directory / "redeemed.json";
    auto used = fs::exists(path) ? Document(Private::Read(path)) : Json::object();
    const auto now = std::time(nullptr);
    for (auto it = used.begin(); it != used.end();) {
        if (it.value().get<std::int64_t>() <= now) it = used.erase(it);
        else ++it;
    }
    const auto id = DigestHex(grant.at("jti").get<std::string>());
    Require(used.size() < 4096 && !used.contains(id) && Timestamp(grant,"exp") > now);
    used[id] = grant.at("exp");
    Private::Write(path, used.dump());
}

std::string Process(bool prepare, const std::string& file, const DownloadKeyReader& readKey) {
    const auto root = Private::Root("KEYFORGE_DOWNLOAD_ROOT");
    const Private::Lock lock(root);
    const auto policy = Document(Private::Read(root / "policy.json"));
    const auto request = Document(Private::Read(file, 8192));
    const auto id = request.at("resource").get<std::string>();
    Require(Identifier(id));
    const auto& resource = policy.at("resources").at(id);
    Require(resource.at("enabled") == true && resource.at("revision").is_number_unsigned() && resource.at("revision") > 0);
    const auto kind = resource.at("kind").get<std::string>();
    // Only the offline provisioning operation can seal a new profile. For every
    // release, verify identity, current network role and fresh MFA before key lookup.
    Json grant;
    if (!prepare) {
        grant = Verify(policy, request, resource);
        // Spend the ticket before decrypting, including on failure. Retry with fresh MFA.
        Consume(root, grant);
    }
    Sensitive output;
    if (kind == "wireguard") {
        const auto account = request.at("account").get<std::string>();
        const auto device = request.at("device").get<std::string>();
        Require(Identifier(account) && Identifier(device) && Identifier(resource.at("network")));
        const auto& profile = resource.at("profiles").at(account).at(device);
        Require(profile.at("enabled") == true);
        if (!prepare) Require(grant.at("clientPublicKey") == profile.at("clientPublicKey"));
        // A shared portal must never silently assign a peer to two devices.
        unsigned matches = 0;
        for (const auto& devices : resource.at("profiles"))
            for (const auto& entry : devices)
                if (entry.at("clientPublicKey") == profile.at("clientPublicKey")) ++matches;
        Require(matches == 1);
        // Membership changes must not invalidate other employees' ciphertext.
        const auto aad = Json::array({"keyforge-download-v1", id, resource.at("network"),
                                      resource.at("revision"), account, device, profile}).dump();
        const auto envelopes = Private::Require(root / "envelopes", true);
        const auto envelope = envelopes / (DigestHex(aad) + ".json");
        if (prepare) {
            Require(!fs::exists(envelope));
            const auto directory = Private::Require(Private::Require(Private::Require(root / "inbox") / id) / account);
            Sensitive source{Private::Read(directory / (device + ".conf"), 16384)};
            CheckProfile(source.data, profile);
            Sensitive encodedKey{readKey(id)}, secret{DecodeBase64Url(encodedKey.data)}, dataKey{RandomBytes(32)};
            Require(secret.data.size() == 32);
            const Json sealed{{"version",1}, {"wrapped",Seal(secret.data,dataKey.data,"key|" + aad)},
                               {"data",Seal(dataKey.data,source.data,"data|" + aad)}};
            Private::Write(envelope, sealed.dump());
            return Json{{"status","sealed"},{"envelope",envelope.filename().string()}}.dump();
        }
        const auto sealed = Document(Private::Read(envelope, 32768));
        Require(sealed.at("version") == 1);
        Sensitive encodedKey{readKey(id)}, secret{DecodeBase64Url(encodedKey.data)};
        Require(secret.data.size() == 32);
        Sensitive dataKey{Open(secret.data,sealed.at("wrapped"),"key|" + aad)};
        output.data = Open(dataKey.data,sealed.at("data"),"data|" + aad);
        CheckProfile(output.data, profile);
    } else {
        Require(!prepare && kind == "server-certificate");
        const auto target = resource.at("target").get<std::string>();
        Require(target.rfind("public/",0) == 0 || target.rfind("internal/",0) == 0);
        const auto item = Document(CertificateCommand("keyforge-export", target, [] { return std::string{}; }));
        Require(item.at("id") == resource.at("issuance"));
        output.data = item.at("certificate").get<std::string>();
    }
    const auto outbox = Private::Require(root / "outbox", true);
    const auto name = RandomId() + (kind == "wireguard" ? ".conf" : ".pem");
    Private::Write(outbox / name, output.data);
    return Json{{"status","released"},{"file",name},
        {"downloadName",kind == "wireguard" ? "vpn-" + DigestHex(id).substr(0,10) + ".conf" : "server.pem"}}.dump();
}
} // namespace
std::string ProtectedDownload(bool prepare, const std::string& request, const DownloadKeyReader& readKey) {
    try {
        return Process(prepare, request, readKey);
    } catch (const std::exception&) {
        throw std::runtime_error("Protected download denied. Check authorization, policy and release state.");
    }
}
} // namespace KeyForge
#endif

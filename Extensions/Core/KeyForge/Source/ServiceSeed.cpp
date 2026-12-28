#include "ServiceSeed.h"
#ifdef __linux__
#include "Utils/PrivateDirectory.h"
#include "json.hpp"
#include <arpa/inet.h>
#include <openssl/evp.h>
#include <openssl/rand.h>
#include <array>
#include <memory>
#include <set>
#include <sstream>

namespace KeyForge {
namespace {
namespace Private = Core::PrivateDirectory;
namespace fs = std::filesystem;
using Json = nlohmann::json;

void Check(bool valid) {
    if (!valid) throw std::invalid_argument("Invalid service seed. Check the service, cluster, endpoint and private input.");
}

void CheckEndpoint(const std::string& host) {
    Check(host.size() <= 253 && host.find('.') != std::string::npos && host.back() != '.' &&
          host.find_first_of("abcdefghijklmnopqrstuvwxyz") != std::string::npos);
    std::istringstream labels(host);
    for (std::string label; std::getline(labels, label, '.');)
        Check(!label.empty() && label.size() <= 63 && label.front() != '-' && label.back() != '-' &&
              label.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") == std::string::npos);
}

std::string Hex(const unsigned char* bytes, size_t count) {
    std::string text;
    for (size_t i = 0; i < count; ++i) {
        text += "0123456789abcdef"[bytes[i] >> 4];
        text += "0123456789abcdef"[bytes[i] & 15];
    }
    return text;
}

std::string Digest(const std::string& text) {
    unsigned char digest[32];
    unsigned len = 0;
    Check(EVP_Digest(text.data(), text.size(), digest, &len, EVP_sha256(), nullptr) == 1 && len == 32);
    return Hex(digest, len);
}

// Each bundle has a single immutable identity. Publish the completion marker
// last. Resuming an interrupted preparation must reuse every existing secret.
class Bundle {
    fs::path dir;
    Private::Lock lock;
    bool complete;
public:
    explicit Bundle(const fs::path& path, const Json& plan)
        : dir(Private::Require(path, true)), lock(dir), complete(fs::exists(dir / "ready")) {
        Put("plan.json", plan.dump());
    }
    void Put(const std::string& name, const std::string& data) const {
        const auto path = dir / name;
        if (fs::exists(path)) {
            if (Private::Read(path) != data)
                throw std::runtime_error("Seed differs from prior state. Refusing to replace credentials or endpoints.");
        } else {
            if (complete) throw std::runtime_error("Incomplete seed. Restore the original bundle from backup.");
            Private::Write(path, data);
        }
    }
    std::string Token(const std::string& name) const {
        const auto path = dir / name;
        if (!fs::exists(path)) {
            std::array<unsigned char, 32> bytes{};
            Check(RAND_priv_bytes(bytes.data(), bytes.size()) == 1);
            Put(name, Hex(bytes.data(), bytes.size()));
            OPENSSL_cleanse(bytes.data(), bytes.size());
        }
        auto token = Private::Read(path, 64);
        Check(token.size() == 64 && token.find_first_not_of("0123456789abcdef") == std::string::npos);
        return token;
    }
    void WireGuard(const std::string& profile) const {
        const std::string name = "keyforge_wireguard-" + profile;
        std::array<unsigned char, 32> key{}, pub{};
        std::array<unsigned char, 45> encoded{};
        struct Wipe {
            std::array<unsigned char, 32>& bytes;
            std::array<unsigned char, 45>& buffer;
            ~Wipe() { OPENSSL_cleanse(bytes.data(), bytes.size()); OPENSSL_cleanse(buffer.data(), buffer.size()); }
        } wipe{key, encoded};
        if (!fs::exists(dir / name)) {
            Check(RAND_priv_bytes(key.data(), key.size()) == 1);
            key[0] &= 248; key[31] = (key[31] & 127) | 64;
            Check(EVP_EncodeBlock(encoded.data(), key.data(), key.size()) == 44);
            Put(name, std::string(reinterpret_cast<char*>(encoded.data()), 44));
        }
        const auto secret = Private::Read(dir / name, 44);
        std::array<unsigned char, 33> raw{};
        Check(secret.size() == 44 && secret.back() == '=' && secret[42] != '=' &&
              EVP_DecodeBlock(raw.data(), reinterpret_cast<const unsigned char*>(secret.data()), 44) == 33);
        std::unique_ptr<EVP_PKEY, decltype(&EVP_PKEY_free)> p(
            EVP_PKEY_new_raw_private_key(EVP_PKEY_X25519, nullptr, raw.data(), key.size()), EVP_PKEY_free);
        OPENSSL_cleanse(raw.data(), raw.size());
        size_t len = pub.size();
        Check(p && EVP_PKEY_get_raw_public_key(p.get(), pub.data(), &len) == 1 && len == pub.size() &&
              EVP_EncodeBlock(encoded.data(), pub.data(), pub.size()) == 44);
        Put("wireguard.pub", std::string(reinterpret_cast<char*>(encoded.data()), 44) + "\n");
    }
};

void Postgres(const Bundle& out, const Json& plan, const std::string& service, const std::string& cluster) {
    const auto host = plan.at("host").get<std::string>();
    const auto role = "nova_" + service + "_" + cluster;
    const auto password = out.Token("keyforge_postgresql-" + service + "-" + cluster + "-application");
    // All interpolated identifiers are derived from restricted service and
    // cluster labels. The password is a fixed-width hex value.
    out.Put("postgresql.sql",
        "\\set ON_ERROR_STOP on\nSET password_encryption = 'scram-sha-256';\n"
        "CREATE ROLE " + role + " LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '" +
        password + "';\nCREATE DATABASE " + role + " OWNER " + role + ";\nREVOKE ALL ON DATABASE " +
        role + " FROM PUBLIC;\n");
    if (service != "mail") return;
    const auto redis = plan.at("redisHost").get<std::string>();
    const auto ca = Private::Read(Private::Require(Private::Root("KEYFORGE_PKI_ROOT") / "authority") / "ca.pem", 16384);
    Check(ca.rfind("-----BEGIN CERTIFICATE-----", 0) == 0);
    const Json settings{{"@type", "PostgreSql"}, {"database", role}, {"host", host}, {"port", 5432},
        {"authUsername", role}, {"authSecret", {{"@type", "Value"}, {"secret", password}}},
        {"useTls", true}, {"allowInvalidCerts", false}, {"tlsSettings", {{"@type", "Custom"},
            {"caCertificates", {{"@type", "Text"}, {"value", ca}}}, {"verifyHostname", true}}}};
    out.Put("keyforge_stalwart-registry-" + cluster, settings.dump());
    const auto token = out.Token("keyforge_stalwart-coordinator-" + cluster);
    out.Put("keyforge_stalwart-coordinator-url-" + cluster, "rediss://:" + token + "@" + redis + ":6380/");
    // Dedicated coordinator instance. Keep the DNS ACL on a separate server.
    out.Put("mail.acl", "user default reset on #" + Digest(token) + " ~* &* +@all -@admin -@dangerous\n");
}

void CheckClient(const std::string& client) {
    in_addr address{};
    Check(client.find('\0') == std::string::npos && inet_pton(AF_INET, client.c_str(), &address) == 1);
    const auto ip = ntohl(address.s_addr);
    Check((ip >> 24) == 10 || (ip >> 20) == 0xac1 || (ip >> 16) == 0xc0a8);
}

void Maria(const Bundle& out, const std::string& cluster, const Json& plan) {
    const auto host = plan.at("host").get<std::string>();
    const auto client = plan.at("client").get<std::string>();
    std::string sql;
    Json bindings = Json::object();
    for (const auto& pair : {std::pair{"api", ""}, {"auth", "AUTH_"}, {"restrictions", "RESTRICTIONS_"}}) {
        const auto schema = "nova" + cluster + pair.first;
        const auto account = "'" + schema + "'@'" + client + "'";
        const auto key = "mariadb-" + cluster + "-" + pair.first;
        const auto password = out.Token("keyforge_" + key);
        sql += "CREATE DATABASE " + schema + " CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
               "CREATE USER " + account + " IDENTIFIED BY '" + password + "' REQUIRE SSL;\n"
               "GRANT SELECT, INSERT, UPDATE, DELETE ON " + schema + ".* TO " + account + ";\n";
        const std::string prefix = pair.second;
        bindings[prefix + "DB_HOST"] = host;
        bindings[prefix + "DB_PORT"] = "3306";
        bindings[prefix + "DB_DATABASE"] = schema;
        bindings[prefix + "DB_USERNAME"] = schema;
        bindings[prefix + "DB_PASSWORD"] = "keyforge://mariadb/" + cluster + "/" + pair.first;
        bindings[prefix + "MYSQL_ATTR_SSL_CA"] = "/run/trust/internal-ca.pem";
    }
    out.Put("mariadb.sql", sql);
    out.Put("api-bindings.json", bindings.dump(2));
}

void Dns(const Bundle& out, const std::string& cluster) {
    const auto cache = out.Token("keyforge_dns-cache");
    const auto writer = out.Token("keyforge_dns-writer");
    const auto reader = out.Token("keyforge_dns-reader");
    const auto snapshot = " ~nova:snapshot:" + cluster;
    out.Put("dns.acl", "user default off\nuser cache reset on #" + Digest(cache) + " ~nova-" + cluster +
        ":* +ping +get +ttl +set +expire\nuser reader reset on #" + Digest(reader) + snapshot +
        " +hmget\nuser writer reset on #" + Digest(writer) + snapshot +
        " +hmget +hset +watch +multi +exec +unwatch\n");
}
}

std::string SeedService(const std::string& request) {
    try {
        const auto plan = Json::parse(Private::Read(request, 4096), nullptr, false);
        const auto service = plan.at("service").get<std::string>();
        const auto cluster = plan.at("cluster").get<std::string>();
        Check(!cluster.empty() && cluster.size() <= 24 &&
              cluster.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789") == std::string::npos);
        std::set<std::string> fields{"service", "cluster"};
        if (service == "api" || service == "mail" || service == "routing") {
            fields.insert("host");
            CheckEndpoint(plan.at("host"));
            if (service == "mail") {
                fields.insert("redisHost");
                CheckEndpoint(plan.at("redisHost"));
            }
            if (service == "api") {
                fields.insert("client");
                CheckClient(plan.at("client"));
            }
        } else Check(service == "dns" || service == "wireguard");
        for (const auto& item : plan.items()) Check(fields.count(item.key()));
        Check(plan.size() == fields.size());
        const auto name = service + "-" + cluster;
        const Bundle out(Private::Root("KEYFORGE_SEED_ROOT") / name, plan);
        if (service == "dns") Dns(out, cluster);
        else if (service == "wireguard") out.WireGuard(cluster);
        else if (service == "api") Maria(out, cluster, plan);
        else Postgres(out, plan, service, cluster);
        out.Put("ready", "v1\n");
        return Json{{"status", "prepared"}, {"bundle", name}, {"applied", false}}.dump();
    } catch (const Json::exception&) {
        throw std::invalid_argument("Invalid seed request.");
    }
}
}
#endif

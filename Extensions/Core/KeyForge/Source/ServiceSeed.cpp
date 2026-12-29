#include "ServiceSeed.h"
#ifdef __linux__
#include "Core/ExtensionRegistry.h"
#include "Utils/PrivateDirectory.h"
#include "json.hpp"
#include <arpa/inet.h>
#include <openssl/evp.h>
#include <openssl/rand.h>
#include <array>
#include <fstream>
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
    std::string TokenKey(const std::string& profile) const {
        return Private::Read(dir / ("keyforge_wireguard-" + profile), 44);
    }
    void PostgreSQL(const std::string& database, const std::string& bindings,
                    bool dns, const std::string& legacy) const {
        // Existing v1 bundles are immutable. Verify the complete old script
        // against the original credentials, never replace a file in place.
        const auto path = dir / "postgresql.sql";
        if (!fs::exists(dir / "postgresql.id") && fs::exists(path) && Private::Read(path) == legacy) return;

        const auto descriptor = Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath("keyforge");
        const auto migration = [&](const char* name) {
            std::ifstream input(fs::path(descriptor).parent_path() / "Content/PostgreSQL" / name);
            if (descriptor.empty() || !input) throw std::runtime_error("Missing PostgreSQL migration.");
            std::string body(std::istreambuf_iterator<char>(input), {});
            if (input.bad() || body.empty()) throw std::runtime_error("Invalid PostgreSQL migration.");
            return body + "\n";
        };
        // The script travels alone to the writer. Identifiers come from
        // validated service and cluster labels. All tokens are fixed hex.
        std::string sql = "-- KeyForge PostgreSQL v2\n\\set ON_ERROR_STOP on\n\\set database " + database +
            "\n\\set bundle " + Token("postgresql.id") + "\n\\set dns " + (dns ? "true\n" : "false\n") +
            bindings + migration("001-service-database.sql");
        if (dns) sql += migration("002-dns-catalog.sql") + migration("seed-dns-catalog.sql");
        Put("postgresql.sql", sql + "COMMIT;\n");
    }
    std::string WireGuard(const std::string& profile, bool single = true) const {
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
        const std::string publicKey(reinterpret_cast<char*>(encoded.data()), 44);
        Put(single ? "wireguard.pub" : name + ".pub", publicKey + "\n");
        return publicKey;
    }
};

void Postgres(const Bundle& out, const Json& plan, const std::string& service, const std::string& cluster) {
    const auto host = plan.at("host").get<std::string>();
    const auto role = "nova_" + service + "_" + cluster;
    const auto password = out.Token("keyforge_postgresql-" + service + "-" + cluster + "-application");
    out.PostgreSQL(role, "\\set application_password " + password + "\n", false,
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

// Laravel's AES-256 application key is an environment-wide identity. Its
// lifetime is independent of database users, node names and deployments.
void AuthApplicationKey(const Bundle& out, const fs::path& directory, const std::string& cluster, bool import) {
    const auto name = "keyforge_content-auth-api-" + cluster + "-app-key";
    const auto path = directory / name;
    std::string value;
    if (fs::exists(path)) {
        value = Private::Read(path, 51);
    } else if (import) {
        value = Private::Read(Private::Root("KEYFORGE_IMPORT_DIRECTORY") / "auth-app-key", 53);
        while (!value.empty() && (value.back() == '\r' || value.back() == '\n')) value.pop_back();
    } else {
        std::array<unsigned char, 32> bytes{};
        std::array<unsigned char, 45> encoded{};
        Check(RAND_priv_bytes(bytes.data(), bytes.size()) == 1);
        Check(EVP_EncodeBlock(encoded.data(), bytes.data(), bytes.size()) == 44);
        value = "base64:" + std::string(reinterpret_cast<char*>(encoded.data()), 44);
        OPENSSL_cleanse(bytes.data(), bytes.size());
        OPENSSL_cleanse(encoded.data(), encoded.size());
    }
    Check(value.size() == 51 && value.rfind("base64:",0) == 0 && value.back() == '=' &&
          value.substr(7,43).find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+/") ==
              std::string::npos && std::string("AEIMQUYcgkosw048").find(value[49]) != std::string::npos);
    out.Put(name, value);
    OPENSSL_cleanse(value.data(), value.size());
    out.Put("auth-bindings.json", Json{{"APP_KEY","keyforge://content/auth-api/" + cluster + "/app-key"}}.dump(2));
}

// Credentials for the native MeshCore / gateway bootstrap. The manifest
// chooses logins only. Database privileges stay in the reviewed migrations.
void ControlAccounts(const Bundle& out, const Json& plan) {
    const auto& accounts = plan.at("logins");
    Check(accounts.is_array() && !accounts.empty());
    std::set<std::string> logins;
    for (const auto& account : accounts) {
        const auto login = account.get<std::string>();
        Check(!login.empty() && login.size() <= 63 && login.front() >= 'a' && login.front() <= 'z'
              && login.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789_") == std::string::npos
              && login.rfind("pg_", 0) != 0 && logins.insert(login).second);
    }
    for (const auto& login : logins) {
        auto password = out.Token("keyforge_postgresql-control-" + login);
        OPENSSL_cleanse(password.data(), password.size());
    }
}

void MariaBinding(Json& bindings, const std::string& prefix, const std::string& host,
                  const std::string& schema, const std::string& login, const std::string& reference) {
    bindings[prefix + "DB_HOST"] = host;
    bindings[prefix + "DB_PORT"] = "3306";
    bindings[prefix + "DB_DATABASE"] = schema;
    bindings[prefix + "DB_USERNAME"] = login;
    bindings[prefix + "DB_PASSWORD"] = "keyforge://mariadb/" + reference;
    bindings[prefix + "MYSQL_ATTR_SSL_CA"] = "/run/trust/internal-ca.pem";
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
        MariaBinding(bindings, pair.second, host, schema, schema, cluster + "/" + pair.first);
    }
    out.Put("mariadb.sql", sql);
    out.Put("api-bindings.json", bindings.dump(2));
}

// Temporary credentials for the two Auth migration connections. Only the
// migration job receives these bindings. Runtime roles remain DML-only.
void AuthDdl(const Bundle& out, const std::string& cluster, const Json& plan) {
    const auto host = plan.at("host").get<std::string>();
    const auto client = plan.at("client").get<std::string>();
    const auto suffix = out.Token("migration.id").substr(0, 16);
    const auto lock = "'nova.authddl." + cluster + "'";
    std::string preflight = "SET SESSION old_passwords=0;\nDELIMITER //\nBEGIN NOT ATOMIC\n"
        "IF COALESCE(GET_LOCK(" + lock + ", 10), 0) <> 1 THEN\n"
        "  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Auth migration setup is busy';\nEND IF;\n";
    std::string schemas, create, drop;
    Json bindings{{"DB_CONNECTION", "AuthConnection"}};
    for (const auto& pair : {std::pair{"auth", "AUTH_"}, {"restrictions", "RESTRICTIONS_"}}) {
        const auto schema = "nova" + cluster + pair.first;
        const auto login = schema + "ddl" + suffix;
        const auto account = "'" + login + "'@'" + client + "'";
        const auto match = "User='" + login + "' AND Host='" + client + "'";
        const auto password = out.Token("keyforge_mariadb-" + cluster + "-migration-" + pair.first);
        MariaBinding(bindings, pair.second, host, schema, login, cluster + "/migration/" + pair.first);
        // Check both identities before the first implicit DDL commit, even
        // during cleanup. Never adopt or drop a colliding user.
        preflight += "IF EXISTS (SELECT 1 FROM mysql.user WHERE " + match +
            " AND NOT (plugin <=> 'mysql_native_password' AND ssl_type <=> 'ANY'"
            " AND BINARY authentication_string <=> PASSWORD('" + password + "'))) THEN\n"
            "  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Unexpected Auth migration account';\nEND IF;\n";
        schemas += "IF NOT EXISTS (SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='" +
            schema + "') THEN\n  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Missing Auth database';\nEND IF;\n";
        create += "IF NOT EXISTS (SELECT 1 FROM mysql.user WHERE " + match + ") THEN\n"
            "  CREATE USER " + account + " IDENTIFIED BY '" + password + "' REQUIRE SSL;\nEND IF;\n"
            "GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES ON " +
            schema + ".* TO " + account + ";\n";
        drop += "DROP USER IF EXISTS " + account + ";\n";
    }
    const auto end = "DO RELEASE_LOCK(" + lock + ");\nEND//\nDELIMITER ;\n";
    out.Put("provision.sql", preflight + schemas + create + end);
    out.Put("teardown.sql", preflight + drop + end);
    out.Put("migration-bindings.json", bindings.dump(2));
}

// The database owner never logs in. Runtime credentials cannot create
// schemas, delete the singleton or grant access to other applications.
void DnsDatabase(const Bundle& out, const std::string& cluster) {
    const auto db = "nova_dns_" + cluster;
    std::string bindings;
    std::string legacy = "\\set ON_ERROR_STOP on\nSET password_encryption = 'scram-sha-256';\n"
        "CREATE ROLE " + db + " NOLOGIN;\nCREATE DATABASE " + db + " OWNER " + db + ";\n"
        "REVOKE ALL ON DATABASE " + db + " FROM PUBLIC;\n";
    for (const std::string access : {"reader", "writer"}) {
        const auto role = db + "_" + access;
        const auto password = out.Token("keyforge_postgresql-dns-" + cluster + "-" + access);
        bindings += "\\set " + access + " " + role + "\n\\set " + access + "_password " + password + "\n";
        legacy += "CREATE ROLE " + role + " LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '" +
            password + "';\nGRANT CONNECT ON DATABASE " + db + " TO " + role + ";\n";
    }
    legacy += "\\connect " + db + "\nREVOKE CREATE ON SCHEMA public FROM PUBLIC;\nSET ROLE " + db + ";\n"
        "CREATE SCHEMA dns;\nCREATE TABLE dns.catalog (singleton boolean PRIMARY KEY CHECK (singleton),"
        " revision integer NOT NULL CHECK (revision BETWEEN 0 AND 2147483646),"
        " zones jsonb NOT NULL CHECK (jsonb_typeof(zones)='array'),"
        " rendered jsonb NOT NULL CHECK (jsonb_typeof(rendered)='object'));\n"
        "INSERT INTO dns.catalog VALUES (true,0,'[]','{}');\n"
        "GRANT USAGE ON SCHEMA dns TO " + db + "_reader, " + db + "_writer;\n"
        "GRANT SELECT ON dns.catalog TO " + db + "_reader, " + db + "_writer;\n"
        "GRANT UPDATE (revision,zones,rendered) ON dns.catalog TO " + db + "_writer;\nRESET ROLE;\n";
    out.PostgreSQL(db, bindings, true, legacy);
}

void ValidateVPN(const Json& plan, bool database) {
    const auto endpoint = plan.at("endpoint").get<std::string>();
    in_addr address{};
    Check(endpoint.find('\0') == std::string::npos && inet_pton(AF_INET, endpoint.c_str(), &address) == 1 &&
          (ntohl(address.s_addr) >> 24) != 0 && (ntohl(address.s_addr) >> 24) != 127 &&
          (ntohl(address.s_addr) >> 28) < 14 && endpoint.rfind("10.76.10.", 0) && endpoint.rfind("10.76.20.", 0) &&
          endpoint.rfind("10.76.30.", 0));
    for (const auto* key : {"mail", "dns", "peers"}) {
        if (database == (std::string(key) == "peers")) continue;
        const auto& peers = plan.at(key);
        Check(peers.is_array() && !peers.empty() && peers.size() <= 253);
        std::set<std::string> seen;
        for (const auto& peer : peers) {
            const auto name = peer.get<std::string>();
            Check(!name.empty() && name.size() <= 32 && name.front() != '-' && name.back() != '-' &&
                  name.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") == std::string::npos &&
                  seen.insert(name).second);
        }
        if (std::string(key) == "dns") Check(seen.count("mirai"));
    }
}

void WorkloadVPN(const Bundle& out, const Json& plan) {
    const auto endpoint = plan.at("endpoint").get<std::string>();
    const auto pub = out.WireGuard("wg-keyforge", false);
    std::string host = "[Interface]\nAddress = 10.76.30.1/32\nListenPort = 51842\nPrivateKey = " +
                       out.TokenKey("wg-keyforge") + "\n";
    unsigned last = 1;
    for (const auto& peer : plan.at("peers")) {
        const auto name = peer.get<std::string>();
        const auto id = "wg-keyforge-" + name;
        const auto source = "10.76.30." + std::to_string(++last) + "/32";
        host += "\n[Peer]\nPublicKey = " + out.WireGuard(id, false) + "\nAllowedIPs = " + source + "\n";
        out.Put(name + ".wg-keyforge.conf", "[Interface]\nAddress = " + source + "\nPrivateKey = " + out.TokenKey(id) +
            "\n\n[Peer]\nPublicKey = " + pub + "\nAllowedIPs = 10.76.30.1/32\nEndpoint = " +
            endpoint + ":51842\nPersistentKeepalive = 25\n");
    }
    out.Put("wg-keyforge.conf", host);
    out.Put("keyforge.env", "KEYFORGE_HOST=10.76.30.1\nKEYFORGE_PORT=8070\n"
        "KEYFORGE_TLS_CERT_FILE=/run/credentials/keyforge.service/fullchain.pem\n"
        "KEYFORGE_TLS_KEY_FILE=/run/credentials/keyforge.service/privkey.pem\n");
    out.Put("keyforge.nft", "table inet nova_kf {\n chain input { type filter hook input priority -10; policy accept;\n"
        "  iifname \"wg-keyforge\" ip daddr 10.76.30.1 tcp dport 8070 accept\n"
        "  iifname \"wg-keyforge\" drop\n  ip daddr 10.76.30.1 tcp dport 8070 drop\n"
        "  ip saddr 10.76.30.0/24 drop\n }\n chain forward { type filter hook forward priority -10; policy accept;\n"
        "  iifname \"wg-keyforge\" drop\n }\n}\n");
}

// One interface per service on the writer. Each host has a distinct key
// and /32 on each interface, even when it runs both mail and DNS.
void DatabaseVPN(const Bundle& out, const Json& plan, const std::string& cluster) {
    const auto endpoint = plan.at("endpoint").get<std::string>();
    std::string hba = "# Install before broader rules. Keep a local administration path.\n";
    std::string firewall = "table inet nova_pg {\n chain input { type filter hook input priority -10; policy accept;\n";
    for (const std::string service : {"mail", "dns"}) {
        const auto& peers = plan.at(service);
        const bool dns = service == "dns";
        const std::string subnet = dns ? "10.76.20." : "10.76.10.";
        const std::string port = dns ? "51841" : "51840";
        const auto iface = "wg-db-" + service;
        const auto ip = subnet + "1";
        const auto pub = out.WireGuard(iface, false);
        std::string config = "[Interface]\nAddress = " + ip + "/32\nListenPort = " + port +
            "\nPrivateKey = " + out.TokenKey(iface) + "\n";
        unsigned last = 1;
        for (const auto& peer : peers) {
            const auto name = peer.get<std::string>();
            const auto id = iface + "-" + name;
            const auto source = subnet + std::to_string(++last) + "/32";
            config += "\n[Peer]\nPublicKey = " + out.WireGuard(id, false) + "\nAllowedIPs = " + source + "\n";
            out.Put(name + "." + iface + ".conf",
                "[Interface]\nAddress = " + source + "\nPrivateKey = " + out.TokenKey(id) +
                "\n\n[Peer]\nPublicKey = " + pub + "\nAllowedIPs = " + ip + "/32\nEndpoint = " +
                endpoint + ":" + port + "\nPersistentKeepalive = 25\n");
            const auto db = "nova_" + service + "_" + cluster;
            const auto allow = [&](const std::string& role) {
                hba += "hostssl " + db + " " + role + " " + source + " scram-sha-256\n";
            };
            allow(dns ? db + "_reader" : db);
            if (dns && name == "mirai") {
                allow(db + "_writer");
            }
        }
        out.Put(iface + ".conf", config);
        firewall += "  iifname \"" + iface + "\" ip daddr " + ip + " tcp dport 5432 accept\n"
            "  iifname \"" + iface + "\" drop\n  ip daddr " + ip + " tcp dport 5432 drop\n"
            "  ip saddr " + subnet + "0/24 drop\n";
    }
    for (const std::string source : {"10.76.10.0/24", "10.76.20.0/24"})
        hba += "host all all " + source + " reject\n";
    const auto roles = "nova_mail_" + cluster + ",nova_dns_" + cluster + "_reader,nova_dns_" + cluster + "_writer";
    hba += "host all " + roles + " all reject\nlocal all " + roles + " reject\n";
    hba += "host nova_mail_" + cluster + ",nova_dns_" + cluster + " all all reject\n";
    out.Put("pg_hba.conf", hba);
    out.Put("database.nft", firewall + " }\n chain forward { type filter hook forward priority -10; policy accept;\n"
        "  iifname { \"wg-db-mail\", \"wg-db-dns\" } drop\n }\n}\n");
    out.Put("postgresql.conf", "listen_addresses = '10.76.10.1,10.76.20.1'\nssl = on\n"
        "ssl_min_protocol_version = 'TLSv1.2'\npassword_encryption = 'scram-sha-256'\n");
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
        if (service == "api" || service == "authddl" || service == "mail" || service == "routing") {
            fields.insert("host");
            CheckEndpoint(plan.at("host"));
            if (service == "mail") {
                fields.insert("redisHost");
                CheckEndpoint(plan.at("redisHost"));
            }
            if (service == "api" || service == "authddl") {
                fields.insert("client");
                CheckClient(plan.at("client"));
            }
        } else if (service == "control") {
            fields.insert("logins");
        } else if (service == "authkey") {
            fields.insert("provision");
            Check(plan.at("provision") == "import" || plan.at("provision") == "new");
        } else if (service == "dbvpn") {
            fields.insert({"mail", "dns", "endpoint"});
            ValidateVPN(plan, true);
        } else if (service == "kfvpn") {
            fields.insert({"peers", "endpoint"});
            ValidateVPN(plan, false);
        } else Check(service == "dns" || service == "dnsdb" || service == "wireguard");
        for (const auto& item : plan.items()) Check(fields.count(item.key()));
        Check(plan.size() == fields.size());
        const auto name = service + "-" + cluster;
        const auto directory = Private::Root("KEYFORGE_SEED_ROOT") / name;
        const Bundle out(directory, plan);
        if (service == "dns") Dns(out, cluster);
        else if (service == "dnsdb") DnsDatabase(out, cluster);
        else if (service == "dbvpn") DatabaseVPN(out, plan, cluster);
        else if (service == "kfvpn") WorkloadVPN(out, plan);
        else if (service == "wireguard") out.WireGuard(cluster);
        else if (service == "control") ControlAccounts(out, plan);
        else if (service == "authkey") AuthApplicationKey(out, directory, cluster, plan.at("provision") == "import");
        else if (service == "api") Maria(out, cluster, plan);
        else if (service == "authddl") AuthDdl(out, cluster, plan);
        else Postgres(out, plan, service, cluster);
        out.Put("ready", "v1\n");
        return Json{{"status", "prepared"}, {"bundle", name}, {"applied", false}}.dump();
    } catch (const Json::exception&) {
        throw std::invalid_argument("Invalid seed request.");
    }
}
}
#endif

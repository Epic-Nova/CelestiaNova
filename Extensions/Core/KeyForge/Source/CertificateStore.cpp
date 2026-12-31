#include "CertificateStore.h"
#include "PivDevice.h"

#ifndef _WIN32
#include "Utils/LocalProcess.h"
#include "Utils/PrivateDirectory.h"
#include "json.hpp"

#include <openssl/err.h>
#include <openssl/pem.h>
#include <openssl/pkcs12.h>
#include <openssl/rand.h>
#include <openssl/x509v3.h>

#include <algorithm>
#include <array>
#include <ctime>
#include <sstream>
#include <set>
#include <memory>
#include <vector>

namespace KeyForge {
namespace {
namespace Private = Core::PrivateDirectory;
namespace fs = std::filesystem;
using Json = nlohmann::json;

template<auto Free>
struct Release {
    template<class T> void operator()(T* value) const { Free(value); }
};
using Bio = std::unique_ptr<BIO, Release<BIO_free>>;
using Key = std::unique_ptr<EVP_PKEY, Release<EVP_PKEY_free>>;
using Cert = std::unique_ptr<X509, Release<X509_free>>;

void Check(bool ok) {
    if (!ok) {
        ERR_clear_error();
        throw std::runtime_error("KeyForge certificate operation failed. Check credentials, validity, name, key and trust chain.");
    }
}

void Validate(const std::string& scope, const std::string& host) {
    if ((scope != "internal" && scope != "client" && scope != "public") || host.empty() || host.size() > 253 ||
        (host.find('.') == std::string::npos && !(scope == "internal" && (host == "celestia" || host == "provider-host"))) || host.back() == '.' ||
        host.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-.") != std::string::npos ||
        host.find_first_of("abcdefghijklmnopqrstuvwxyz") == std::string::npos)
        throw std::invalid_argument("Expected internal, client or public and a canonical lowercase DNS hostname.");
    std::string_view remaining(host);
    while (!remaining.empty()) {
        const auto dot = remaining.find('.');
        const auto label = remaining.substr(0, dot);
        Check(!label.empty() && label.size() <= 63 && label.front() != '-' && label.back() != '-');
        if (dot == std::string_view::npos) break;
        remaining.remove_prefix(dot + 1);
    }
}

template<class Writer>
std::string Pem(Writer writer) {
    Bio buffer(BIO_new(BIO_s_mem()));
    Check(buffer && writer(buffer.get()) == 1);
    char* bytes = nullptr;
    const auto count = BIO_get_mem_data(buffer.get(), &bytes);
    Check(count > 0);
    return {bytes, static_cast<std::size_t>(count)};
}

std::string PublicCertificate(X509* cert) {
    return Pem([&](BIO* bio) { return PEM_write_bio_X509(bio, cert); });
}

std::string PrivateKey(EVP_PKEY* key, const std::string& password = {}) {
    return Pem([&](BIO* bio) {
        return PEM_write_bio_PKCS8PrivateKey(bio, key, password.empty() ? nullptr : EVP_aes_256_cbc(),
            password.data(), static_cast<int>(password.size()), nullptr, nullptr);
    });
}

Key ReadKey(const fs::path& path, const std::string& password = {}) {
    const auto bytes = Private::Read(path);
    Bio buffer(BIO_new_mem_buf(bytes.data(), static_cast<int>(bytes.size())));
    Check(buffer != nullptr);
    Key key(PEM_read_bio_PrivateKey(buffer.get(), nullptr, [](char* output, int size, int, void* context) {
        const auto& pass = *static_cast<const std::string*>(context);
        if (pass.size() > static_cast<std::size_t>(size)) return -1;
        std::copy(pass.begin(), pass.end(), output);
        return static_cast<int>(pass.size());
    }, const_cast<std::string*>(&password)));
    Check(key != nullptr);
    return key;
}

std::vector<Cert> Chain(const fs::path& path) {
    const auto bytes = Private::Read(path);
    Bio buffer(BIO_new_mem_buf(bytes.data(), static_cast<int>(bytes.size())));
    Check(buffer != nullptr);
    std::vector<Cert> chain;
    while (auto* cert = PEM_read_bio_X509(buffer.get(), nullptr, nullptr, nullptr)) {
        chain.emplace_back(cert);
        Check(chain.size() <= 16);
    }
    ERR_clear_error();
    Check(!chain.empty());
    return chain;
}

std::string RandomId() {
    std::array<unsigned char, 16> bytes{};
    Check(RAND_bytes(bytes.data(), bytes.size()) == 1);
    std::string id;
    constexpr char digits[] = "0123456789abcdef";
    for (auto byte : bytes) {
        id += digits[byte >> 4];
        id += digits[byte & 15];
    }
    return id;
}

void SetSerial(ASN1_INTEGER* number, const std::string& id) {
    BIGNUM* value = nullptr;
    const auto digits = BN_hex2bn(&value, id.c_str());
    const std::unique_ptr<BIGNUM, Release<BN_free>> guard(value);
    Check(digits >= 32 && digits <= 40 && digits == static_cast<int>(id.size()) && !BN_is_zero(value) && BN_to_ASN1_INTEGER(value, number));
}

Key Generate() {
    Key key(EVP_PKEY_Q_keygen(nullptr, nullptr, "EC", "prime256v1"));
    Check(key != nullptr);
    return key;
}

Cert Issue(const std::string& name, const std::string& id, EVP_PKEY* key, X509* issuer, EVP_PKEY* signingKey,
           bool client = false) {
    const bool ca = !issuer;
    Cert cert(X509_new());
    Check(cert && X509_set_version(cert.get(), 2) && X509_set_pubkey(cert.get(), key));
    SetSerial(X509_get_serialNumber(cert.get()), id);
    Check(X509_gmtime_adj(X509_getm_notBefore(cert.get()), -60) &&
          X509_gmtime_adj(X509_getm_notAfter(cert.get()), (ca ? 3650L : 90L) * 86400));
    auto* subject = X509_get_subject_name(cert.get());
    const auto cn = name.size() <= 64 ? name : "Celestia server";
    Check(X509_NAME_add_entry_by_txt(subject, "CN", MBSTRING_ASC,
        reinterpret_cast<const unsigned char*>(cn.c_str()), -1, -1, 0) == 1);
    if (ca) issuer = cert.get();
    Check(X509_set_issuer_name(cert.get(), X509_get_subject_name(issuer)));
    X509V3_CTX context{};
    X509V3_set_ctx(&context, issuer, cert.get(), nullptr, nullptr, 0);
    const auto extension = [&](int nid, const std::string& value) {
        std::unique_ptr<X509_EXTENSION, Release<X509_EXTENSION_free>> ext(
            X509V3_EXT_conf_nid(nullptr, &context, nid, value.c_str()));
        Check(ext && X509_add_ext(cert.get(), ext.get(), -1));
    };
    extension(NID_basic_constraints, ca ? "critical,CA:TRUE,pathlen:0" : "critical,CA:FALSE");
    extension(NID_key_usage, ca ? "critical,keyCertSign,cRLSign" : "critical,digitalSignature");
    extension(NID_subject_key_identifier, "hash");
    extension(NID_authority_key_identifier, "keyid:always");
    if (!ca) {
        extension(NID_ext_key_usage, client ? "clientAuth" : "serverAuth");
        extension(NID_subject_alt_name, "DNS:" + name);
    }
    Check(X509_sign(cert.get(), signingKey, EVP_sha256()) > 0);
    return cert;
}

void Verify(const std::vector<Cert>& chain, EVP_PKEY* key, const std::string& host, X509* ca, bool client) {
    auto* leaf = chain.front().get();
    Check(X509_check_ca(leaf) == 0 && X509_check_private_key(leaf, key) &&
          X509_check_host(leaf, host.data(), host.size(), X509_CHECK_FLAG_NEVER_CHECK_SUBJECT, nullptr) == 1);
    std::unique_ptr<X509_STORE, Release<X509_STORE_free>> store(X509_STORE_new());
    std::unique_ptr<X509_STORE_CTX, Release<X509_STORE_CTX_free>> context(X509_STORE_CTX_new());
    const auto freeStack = [](STACK_OF(X509)* stack) { sk_X509_free(stack); };
    std::unique_ptr<STACK_OF(X509), decltype(freeStack)> extra(sk_X509_new_null(), freeStack);
    Check(store && context && extra);
    Check(ca ? X509_STORE_add_cert(store.get(), ca) == 1 : X509_STORE_set_default_paths(store.get()) == 1);
    for (std::size_t i = 1; i < chain.size(); ++i) Check(sk_X509_push(extra.get(), chain[i].get()) > 0);
    Check(X509_STORE_CTX_init(context.get(), store.get(), leaf, extra.get()) &&
          X509_STORE_CTX_set_purpose(context.get(), client ? X509_PURPOSE_SSL_CLIENT : X509_PURPOSE_SSL_SERVER) && X509_verify_cert(context.get()) == 1);
}

// A failed helper or import must not leave a second copy of a private key.
// Cleanup is confined to the unique directory created by this request.
class PendingCertificate {
public:
    explicit PendingCertificate(const fs::path& path) : path_(path) {
        Check(mkdir(path_.c_str(), 0700) == 0);
    }
    PendingCertificate(const PendingCertificate&) = delete;
    PendingCertificate& operator=(const PendingCertificate&) = delete;
    ~PendingCertificate() {
        if (pending_) {
            std::error_code ignored;
            fs::remove_all(path_, ignored);
        }
    }
    void Keep() noexcept { pending_ = false; }

private:
    fs::path path_;
    bool pending_ = true;
};

#ifdef NOVA_YKPIV
using Request = std::unique_ptr<X509_REQ, Release<X509_REQ_free>>;

std::string Fingerprint(EVP_PKEY* key) {
    std::array<unsigned char, 32> digest{};
    const auto len = i2d_PUBKEY(key, nullptr);
    Check(len > 0);
    std::vector<unsigned char> encoded(len);
    auto* out = encoded.data();
    unsigned size = 0;
    Check(i2d_PUBKEY(key, &out) == len && EVP_Digest(encoded.data(), encoded.size(),
          digest.data(), &size, EVP_sha256(), nullptr) == 1 && size == digest.size());
    std::string hex;
    for (auto byte : digest) {
        hex += "0123456789abcdef"[byte >> 4];
        hex += "0123456789abcdef"[byte & 15];
    }
    return hex;
}

std::string Der(X509* cert) {
    const auto len = i2d_X509(cert, nullptr);
    Check(len > 0);
    std::string data(len, '\0');
    auto* out = reinterpret_cast<unsigned char*>(data.data());
    Check(i2d_X509(cert, &out) == len);
    return data;
}

Request PivRequest(PivDevice& device, EVP_PKEY* key, const Json& identity) {
    Request csr(X509_REQ_new());
    Check(csr && X509_REQ_set_version(csr.get(), 0) && X509_REQ_set_pubkey(csr.get(), key));
    auto* subject = X509_REQ_get_subject_name(csr.get());
    for (const auto& pair : {std::pair{"account", "UID"}, {"name", "CN"}, {"email", "emailAddress"},
                             {"department", "OU"}, {"givenName", "GN"}, {"surname", "SN"}}) {
        if (!identity.contains(pair.first)) continue;
        const auto text = identity.at(pair.first).get<std::string>();
        Check(X509_NAME_add_entry_by_txt(subject, pair.second, MBSTRING_UTF8,
            reinterpret_cast<const unsigned char*>(text.data()), static_cast<int>(text.size()), -1, 0) == 1);
    }
    const auto nonce = RandomId();
    Check(X509_REQ_add1_attr_by_NID(csr.get(), NID_pkcs9_challengePassword, MBSTRING_ASC,
          reinterpret_cast<const unsigned char*>(nonce.data()), static_cast<int>(nonce.size())) == 1);
    const int n = i2d_re_X509_REQ_tbs(csr.get(), nullptr);
    Check(n > 0);
    std::string tbs(n, '\0');
    auto* ptr = reinterpret_cast<unsigned char*>(tbs.data());
    Check(i2d_re_X509_REQ_tbs(csr.get(), &ptr) == n);
    const auto signedBytes = device.Sign(tbs);
    std::unique_ptr<X509_ALGOR, Release<X509_ALGOR_free>> alg(X509_ALGOR_new());
    std::unique_ptr<ASN1_BIT_STRING, Release<ASN1_BIT_STRING_free>> sig(ASN1_BIT_STRING_new());
    Check(alg && sig && X509_ALGOR_set0(alg.get(), OBJ_nid2obj(NID_ecdsa_with_SHA256), V_ASN1_UNDEF, nullptr) &&
          X509_REQ_set1_signature_algo(csr.get(), alg.get()) && ASN1_STRING_set(sig.get(), signedBytes.data(), signedBytes.size()));
    sig->flags = (sig->flags & ~7L) | ASN1_STRING_FLAG_BITS_LEFT;
    X509_REQ_set0_signature(csr.get(), sig.release());
    Check(X509_REQ_verify(csr.get(), key) == 1);
    return csr;
}

Cert PivCertificate(X509_REQ* request, const std::string& slot, X509* ca, EVP_PKEY* signer, const std::string& id) {
    Cert cert(X509_new());
    Check(cert && X509_set_version(cert.get(), 2) && X509_set_pubkey(cert.get(), X509_REQ_get0_pubkey(request)) &&
          X509_set_subject_name(cert.get(), X509_REQ_get_subject_name(request)) &&
          X509_set_issuer_name(cert.get(), X509_get_subject_name(ca)));
    SetSerial(X509_get_serialNumber(cert.get()), id);
    Check(X509_gmtime_adj(X509_getm_notBefore(cert.get()), -60) &&
          X509_gmtime_adj(X509_getm_notAfter(cert.get()), 365L * 86400));
    X509V3_CTX context{};
    X509V3_set_ctx(&context, ca, cert.get(), nullptr, nullptr, 0);
    const auto add = [&](int nid, const char* text) {
        std::unique_ptr<X509_EXTENSION, Release<X509_EXTENSION_free>> extension(
            X509V3_EXT_conf_nid(nullptr, &context, nid, text));
        Check(extension && X509_add_ext(cert.get(), extension.get(), -1));
    };
    add(NID_basic_constraints, "critical,CA:FALSE");
    add(NID_key_usage, slot == "9d" ? "critical,keyAgreement" : "critical,digitalSignature");
    add(NID_ext_key_usage, slot == "9d" || slot == "9c" ? "emailProtection" : "clientAuth");
    add(NID_subject_alt_name, "email:copy");
    add(NID_subject_key_identifier, "hash");
    add(NID_authority_key_identifier, "keyid:always");
    Check(X509_sign(cert.get(), signer, EVP_sha256()) > 0 && X509_verify(cert.get(), X509_get0_pubkey(ca)) == 1);
    return cert;
}

Key ImportPivKey() {
    const auto path = Private::Root("KEYFORGE_PIV_IMPORT_DIRECTORY") / "key.pem";
    const auto* credentials = std::getenv("CREDENTIALS_DIRECTORY");
    Check(credentials && *credentials == '/');
    auto password = Private::Read(fs::path(credentials) / "keyforge_piv-import-password", 512);
    struct Clear { std::string& s; ~Clear(){ OPENSSL_cleanse(s.data(), s.size()); } } clear{password};
    while (!password.empty() && (password.back() == '\n' || password.back() == '\r')) password.pop_back();
    Check(password.size() >= 24);
    const auto pem = Private::Read(path, 16384);
    Bio bio(BIO_new_mem_buf(pem.data(), pem.size()));
    Check(bio && pem.rfind("-----BEGIN ENCRYPTED PRIVATE KEY-----", 0) == 0);
    std::unique_ptr<X509_SIG, Release<X509_SIG_free>> encrypted(PEM_read_bio_PKCS8(bio.get(), nullptr, nullptr, nullptr));
    Check(encrypted != nullptr);
    std::unique_ptr<PKCS8_PRIV_KEY_INFO, Release<PKCS8_PRIV_KEY_INFO_free>> info(
        PKCS8_decrypt(encrypted.get(), password.data(), password.size()));
    Check(info != nullptr);
    Key key(EVP_PKCS82PKEY(info.get()));
    char group[64]{};
    Check(key && EVP_PKEY_is_a(key.get(), "EC") && EVP_PKEY_get_group_name(key.get(), group, sizeof(group), nullptr) &&
          OBJ_txt2nid(group) == NID_X9_62_prime256v1);
    std::unique_ptr<EVP_PKEY_CTX, Release<EVP_PKEY_CTX_free>> ctx(EVP_PKEY_CTX_new(key.get(), nullptr));
    Check(ctx && EVP_PKEY_pairwise_check(ctx.get()) == 1);
    return key;
}

void ValidateIdentity(const Json& identity) {
    Check(identity.is_object() && identity.contains("account") && identity.contains("name") && identity.contains("email"));
    for (const auto& item : identity.items()) {
        const auto& key = item.key();
        Check(key == "account" || key == "name" || key == "email" || key == "givenName" ||
              key == "surname" || key == "department");
        const auto s = item.value().get<std::string>();
        Check(!s.empty() && s.size() <= 64 && s.find_first_of("\r\n\0", 0, 3) == std::string::npos);
        if (key == "account") Check(s.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-_") == std::string::npos);
        if (key == "email") {
            const auto at = s.find('@');
            Check(at && at != std::string::npos && at == s.rfind('@') &&
                  std::all_of(s.begin(), s.end(), [](unsigned char ch) { return ch > 32 && ch < 127; }));
            Validate("internal", s.substr(at + 1));
        }
    }
}
#endif

class Store {
    fs::path root_ = Private::Root("KEYFORGE_PKI_ROOT");
    Private::Lock lock_{root_};
    fs::path authority_ = root_ / "authority";
    fs::path index_ = root_ / "index.json";
    Json index = fs::exists(index_) ? Json::parse(Private::Read(index_)) : Json{
        {"active", Json::object()}, {"revoked", Json::object()}, {"issued", Json::array()}};
    CaPassword password_;

    fs::path Directory(const std::string& id) const {
        Check(id.size() == 32 && id.find_first_not_of("0123456789abcdef") == std::string::npos);
        return Private::Require(root_ / id);
    }

    Cert Root() const {
        auto chain = Chain(Private::Require(authority_) / "ca.pem");
        return std::move(chain.front());
    }

    void VerifyLeaf(const std::vector<Cert>& chain, EVP_PKEY* key, const std::string& host, X509* ca, bool client) const {
        Verify(chain, key, host, ca, client);
        // Operators may also install the internal CA in the machine trust
        // store. That must never qualify one of our own leaves as public.
        if (!ca && fs::exists(authority_)) {
            const auto root = Root();
            if (X509_check_issued(root.get(), chain.front().get()) == X509_V_OK)
                throw std::runtime_error("The internal CA cannot issue a public certificate.");
        }
    }

    Key Signer(X509* ca) const {
        auto key = ReadKey(authority_ / "ca.key", password_());
        Check(X509_check_private_key(ca, key.get()) == 1);
        return key;
    }

    // The fingerprint is the confirmation value for root replacement. Index
    // serials from openssl ca are variable-width hexadecimal (up to 20 bytes).
    static std::string RootFingerprint(X509* cert) {
        unsigned char bytes[EVP_MAX_MD_SIZE]{};
        unsigned size{};
        Check(X509_digest(cert, EVP_sha256(), bytes, &size) == 1 && size == 32);
        std::string result;
        for (unsigned i = 0; i < size; ++i) {
            result += "0123456789abcdef"[bytes[i] >> 4];
            result += "0123456789abcdef"[bytes[i] & 15];
        }
        return result;
    }

    static std::string LegacySerial(std::string serial) {
        Check(!serial.empty() && serial.size() <= 40 &&
              serial.find_first_not_of("0123456789abcdefABCDEF") == std::string::npos);
        serial.erase(0, serial.find_first_not_of('0'));
        Check(!serial.empty());
        for (auto& ch : serial) if (ch >= 'A' && ch <= 'F') ch += 'a' - 'A';
        if (serial.size() < 32) serial.insert(0, 32 - serial.size(), '0');
        return serial;
    }

    static std::time_t LegacyTime(const std::string& text) {
        std::unique_ptr<ASN1_TIME, Release<ASN1_TIME_free>> value(ASN1_TIME_new());
        std::tm time{};
        Check(value && ASN1_TIME_set_string_X509(value.get(), text.c_str()) == 1 &&
              ASN1_TIME_to_tm(value.get(), &time) == 1);
        return timegm(&time);
    }

    void LoadIndex(const std::string& data) {
        Check(data.find('\0') == std::string::npos);
        std::istringstream input(data);
        std::set<std::string> seen;
        for (std::string line; std::getline(input, line);) {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            if (line.empty()) continue;
            std::istringstream row(line);
            std::array<std::string, 6> f;
            for (auto& field : f) Check(bool(std::getline(row, field, '\t')));
            Check(row.eof() && (f[0] == "V" || f[0] == "R" || f[0] == "E") &&
                  (f[0] == "R") == !f[2].empty() && !f[5].empty());
            const auto serial = LegacySerial(f[3]);
            Check(seen.insert(serial).second);
            index["issued"].push_back({{"id", serial}, {"name", "legacy/" + serial},
                {"expiresAt", LegacyTime(f[1])}, {"legacyStatus", f[0]}});
            if (f[0] == "R") index["revoked"][serial] = LegacyTime(f[2].substr(0, f[2].find(',')));
        }
    }

    Json Adopt() {
        Check(!fs::exists(authority_) && !fs::exists(index_));
        const auto src = Private::Root("KEYFORGE_LEGACY_CA_ROOT");
        auto chain = Chain(Private::Require(src / "certs") / "ca.cert.pem");
        auto* ca = chain.front().get();
        auto fingerprint = RootFingerprint(ca);
        // Never trust the example authority distributed with the old scripts.
        Check(fingerprint != "d1a8a3f8ee883d85080d001de44cda56d8804269105f5ca21780988030380cf6");
        const auto password = password_();
        Check(password.size() >= 24 && password.size() <= 512);
        const auto key = ReadKey(Private::Require(src / "private") / "ca.key.pem", Private::Read(src / "import-password", 512));
        const auto usage = X509_get_key_usage(ca);
        Check(chain.size() == 1 && X509_check_ca(ca) > 0 && X509_check_issued(ca, ca) == X509_V_OK &&
              (usage & KU_KEY_CERT_SIGN) && (usage & KU_CRL_SIGN) &&
              X509_cmp_current_time(X509_get0_notBefore(ca)) < 0 && X509_cmp_current_time(X509_get0_notAfter(ca)) > 0 &&
              EVP_PKEY_get_security_bits(key.get()) >= 112 && X509_check_private_key(ca, key.get()) == 1 &&
              X509_verify(ca, key.get()) == 1);
        const auto data = Private::Read(src / "index.txt");
        LoadIndex(data);
        auto serial = Private::Read(src / "serial", 64);
        while (!serial.empty() && (serial.back() == '\r' || serial.back() == '\n')) serial.pop_back();
        index["legacyNextSerial"] = LegacySerial(serial);
        const auto stage = root_ / RandomId();
        PendingCertificate pending(stage);
        Private::Write(stage / "ca.key", PrivateKey(key.get(), password));
        Private::Write(stage / "ca.pem", PublicCertificate(ca));
        Private::Write(stage / "index.txt", data);
        Private::Write(stage / "serial", serial + "\n");
        // Prepare the CRL and validate the index before exposing this signer.
        authority_ = stage;
        Crl();
        Save();
        fs::rename(stage, root_ / "authority");
        pending.Keep();
        return {{"status", "adopted"}, {"sha256", fingerprint}, {"issued", index.at("issued").size()},
                {"revoked", index.at("revoked").size()}};
    }

    Json Reset(const std::string& expected) {
        const auto signer = Root();
        Check(RootFingerprint(signer.get()) == expected);
        Crl();
        const auto archive = Private::Require(root_ / "archive", true) / expected;
        Check(!fs::exists(archive));
        PendingCertificate pending(archive);
        Private::Write(archive / "index.json", index.dump());
        auto retained = Json{{"active", Json::object()}, {"revoked", Json::object()}, {"issued", Json::array()}};
        for (const auto& entry : index.at("active").items())
            if (entry.key().rfind("public/", 0) == 0) retained["active"][entry.key()] = entry.value();
        for (const auto& row : index.at("issued"))
            if (row.at("name").get<std::string>().rfind("public/", 0) == 0) retained["issued"].push_back(row);
        // Disable signing first. A failed operation must never remove the
        // archived key or let the old root sign with an empty revocation list.
        pending.Keep();
        fs::rename(authority_, archive / "authority");
        index = std::move(retained);
        Save();
        return {{"status", "archived"}, {"sha256", expected}, {"requiresInit", true}};
    }

    void Save() const {
        const auto encoded = index.dump();
        if (encoded.size() > 1024 * 1024) throw std::runtime_error("Certificate inventory full.");
        Private::Write(index_, encoded);
    }

    std::string Crl() const {
        const auto ca = Root();
        const auto key = Signer(ca.get());
        std::unique_ptr<X509_CRL, Release<X509_CRL_free>> crl(X509_CRL_new());
        std::unique_ptr<ASN1_TIME, Release<ASN1_TIME_free>> when(ASN1_TIME_new());
        Check(crl && when && X509_CRL_set_version(crl.get(), 1) &&
              X509_CRL_set_issuer_name(crl.get(), X509_get_subject_name(ca.get())) &&
              X509_gmtime_adj(when.get(), -60) && X509_CRL_set1_lastUpdate(crl.get(), when.get()) &&
              X509_gmtime_adj(when.get(), 7 * 86400) && X509_CRL_set1_nextUpdate(crl.get(), when.get()));
        for (const auto& entry : index.at("revoked").items()) {
            std::unique_ptr<X509_REVOKED, Release<X509_REVOKED_free>> revoked(X509_REVOKED_new());
            std::unique_ptr<ASN1_INTEGER, Release<ASN1_INTEGER_free>> serial(ASN1_INTEGER_new());
            Check(revoked && serial);
            SetSerial(serial.get(), entry.key());
            Check(ASN1_TIME_set(when.get(), entry.value().get<std::time_t>()) &&
                  X509_REVOKED_set_serialNumber(revoked.get(), serial.get()) &&
                  X509_REVOKED_set_revocationDate(revoked.get(), when.get()) && X509_CRL_add0_revoked(crl.get(), revoked.get()));
            revoked.release();
        }
        Check(X509_CRL_sort(crl.get()) && X509_CRL_sign(crl.get(), key.get(), EVP_sha256()) > 0);
        const auto pem = Pem([&](BIO* bio) { return PEM_write_bio_X509_CRL(bio, crl.get()); });
        Private::Write(authority_ / "crl.pem", pem);
        return pem;
    }

public:
    explicit Store(CaPassword password) : password_(std::move(password)) {}

    CertificateFiles Ensure(const std::string& scope, const std::string& host, bool force = false, bool import = false) {
        Validate(scope, host);
        const auto name = scope + "/" + host;
        const bool client = scope == "client";
        const auto ca = scope == "internal" || client ? Root() : Cert{};
        auto& current = index.at("active");
        if (!force && current.contains(name)) {
            const auto prior = current.at(name).get<std::string>();
            if (index.at("revoked").contains(prior)) throw std::runtime_error("Revoked certificate. Explicit renewal required.");
            const auto dir = Directory(prior);
            const auto chain = Chain(dir / "fullchain.pem");
            auto cutoff = std::time(nullptr) + 14 * 86400;
            if (X509_cmp_time(X509_get0_notAfter(chain.front().get()), &cutoff) > 0) {
                VerifyLeaf(chain, ReadKey(dir / "privkey.pem").get(), host, ca.get(), client);
                return {(dir / "fullchain.pem").string(), (dir / "privkey.pem").string()};
            }
        }
        const auto id = RandomId();
        const auto dir = root_ / id;
        PendingCertificate pending(dir);
        const auto certPath = dir / "fullchain.pem";
        const auto keyPath = dir / "privkey.pem";
        if (ca) {
            const auto key = Generate();
            const auto signer = Signer(ca.get());
            auto cutoff = std::time(nullptr) + 90 * 86400;
            Check(X509_cmp_time(X509_get0_notAfter(ca.get()), &cutoff) > 0);
            const auto cert = Issue(host, id, key.get(), ca.get(), signer.get(), client);
            Private::Write(certPath, PublicCertificate(cert.get()));
            Private::Write(keyPath, PrivateKey(key.get()));
        } else {
            if (import) {
                const auto source = Private::Root("KEYFORGE_IMPORT_DIRECTORY");
                Private::Write(certPath, Private::Read(source / "fullchain.pem"));
                Private::Write(keyPath, Private::Read(source / "privkey.pem"));
            } else {
                const auto* helper = std::getenv("KEYFORGE_PUBLIC_ISSUER");
                struct stat info{};
                if (!helper || !fs::path(helper).is_absolute() || lstat(helper, &info) || !S_ISREG(info.st_mode) ||
                    (info.st_uid != 0 && info.st_uid != geteuid()) || (info.st_mode & 0022))
                    throw std::runtime_error("Configure KEYFORGE_PUBLIC_ISSUER with a protected absolute executable.");
                Core::LocalProcess::Options options;
                options.timeout = std::chrono::minutes(10);
                const auto result = Core::LocalProcess::Run(helper, {host, dir.string()}, options);
                if (result.exitCode || !result.error.empty()) throw std::runtime_error("Public issuer failed.");
            }
        }
        const auto chain = Chain(certPath);
        const auto key = ReadKey(keyPath);
        VerifyLeaf(chain, key.get(), host, ca.get(), client);
        if (!ca) {
            std::string canonical;
            for (const auto& cert : chain) canonical += PublicCertificate(cert.get());
            Private::Write(certPath, canonical);
            Private::Write(keyPath, PrivateKey(key.get()));
        }
        current[name] = id;
        index.at("issued").push_back({{"name", name}, {"id", id}, {"issuedAt", std::time(nullptr)}});
        // Once the index is renamed it can refer to these files even if
        // synchronizing the parent directory subsequently fails.
        pending.Keep();
        Save();
        return {certPath.string(), keyPath.string()};
    }

#ifdef NOVA_YKPIV
    Json Piv(const fs::path& path) {
        const auto request = Json::parse(Private::Read(path, 8192), nullptr, false);
        Check(request.is_object());
        for (const auto& member : request.items()) {
            const auto& k = member.key();
            Check(k == "action" || k == "serial" || k == "slot" || k == "role" || k == "identity" ||
                  k == "sourceId" || k == "confirm" || k == "expectedSpki");
        }
        const auto action = request.value("action", "");
        const auto slot = request.value("slot", "");
        Check(slot == "9a" || slot == "9c" || slot == "9d" || slot == "9e");
        Check(request.at("serial").is_number_unsigned() && request.at("serial") > 0 && request.at("serial") <= UINT32_MAX);
        const auto serial = request.at("serial").get<uint32_t>();
        const auto target = std::to_string(serial) + "/" + slot;
        PivDevice device(serial, static_cast<unsigned char>(std::stoul(slot, nullptr, 16)));
        auto key = device.ReadPublic();
        const auto existing = device.Certificate();
        if (action == "inspect")
            return {{"status", "inspected"}, {"target", target}, {"certificatePresent", !existing.empty()},
                    {"spkiSha256", key ? Fingerprint(key.get()) : ""}};

        const bool imported = action == "import" || action == "mirror";
        const bool rotating = action == "rotate";
        const bool resume = action == "resume";
        const bool create = action == "generate" || rotating || imported;
        Check((create || resume || action == "enroll" || action == "renew") &&
              request.value("confirm", "") == action + "/" + target);
        const auto identity = request.at("identity");
        ValidateIdentity(identity);
        const auto role = request.value("role", "");
        Check(role == "main" || role == "backup");
        const auto account = identity.at("account").get<std::string>();
        const auto name = "piv/" + account + "/" + target;
        if (!index.contains("piv")) index["piv"] = Json::object();
        auto& devices = index.at("piv");
        auto& active = index.at("active");
        const auto blocked = [&](const std::string& id) { return index.at("revoked").contains(id); };
        const auto source = request.value("sourceId", "");
        if (resume) {
            Check(devices.contains(target) && devices.at(target).at("status") == "pending");
        } else if (index.dump().size() + 4096 > 1024 * 1024) {
            throw std::runtime_error("Insufficient inventory space for a new PIV issuance.");
        }
        if (!rotating && action != "mirror" && action != "renew") Check(source.empty());
        if (create && (key || !existing.empty() || devices.contains(target)))
            throw std::runtime_error("Use an empty unassigned slot. Existing PIV keys cannot be overwritten.");
        if (action == "enroll") {
            Check(key && !devices.contains(target) && request.value("expectedSpki", "") == Fingerprint(key.get()));
            if (!existing.empty()) {
                const auto* cursor = reinterpret_cast<const unsigned char*>(existing.data());
                Cert previous(d2i_X509(nullptr, &cursor, existing.size()));
                Check(previous && EVP_PKEY_eq(X509_get0_pubkey(previous.get()), key.get()) == 1);
            }
        }
        if (action == "renew" || resume) {
            const auto& previous = devices.at(target);
            Check(key && previous.at("identity") == identity && previous.at("role") == role &&
                  previous.at("spkiSha256") == Fingerprint(key.get()) && !blocked(previous.at("id")));
            if (!resume) {
                Check(previous.at("status") == "active" && previous.at("id") == source &&
                      existing == Der(Chain(Directory(source) / "fullchain.pem").front().get()));
                for (const auto& other : devices.items())
                    if (other.key() != target && other.value().at("id") == source)
                        throw std::runtime_error("Rotate a mirrored credential as a group.");
            }
        }
        if (rotating || action == "mirror") {
            Check(!source.empty() && !blocked(source) && std::any_of(devices.begin(), devices.end(), [&](const Json& d) {
                return d.at("id") == source && d.at("status") == "active" && d.at("slot") == slot &&
                       d.at("identity") == identity && d.at("serial") != serial;
            }));
        }
        auto ca = Root();
        auto signer = Signer(ca.get());
        auto cutoff = std::time(nullptr) + 365L * 86400;
        Check(X509_cmp_current_time(X509_get0_notBefore(ca.get())) < 0 && X509_cmp_time(X509_get0_notAfter(ca.get()), &cutoff) > 0);
        auto external = imported ? ImportPivKey() : Key{};
        const auto unique = [&](const std::string& fingerprint) {
            for (const auto& issuance : index.at("issued")) {
                if (issuance.value("spkiSha256", "") != fingerprint) continue;
                if (blocked(issuance.at("id")) || (issuance.at("name") != name &&
                    !(action == "mirror" && issuance.at("id") == source) &&
                    !(resume && issuance.at("id") == devices.at(target).at("id"))))
                    throw std::runtime_error("PIV key is revoked or registered to another device.");
            }
        };
        if (external) unique(Fingerprint(external.get()));
        if (action == "mirror") {
            auto chain = Chain(Directory(source) / "fullchain.pem");
            Check(X509_check_private_key(chain.front().get(), external.get()) == 1 &&
                  X509_cmp_current_time(X509_get0_notAfter(chain.front().get())) > 0);
        }
        device.Authorize();
        if (create) device.Create(external.get());
        auto current = device.ReadPublic();
        Check(current && (!key || EVP_PKEY_eq(key.get(), current.get()) == 1) &&
              (!external || EVP_PKEY_eq(current.get(), external.get()) == 1));
        const auto fp = Fingerprint(current.get());
        unique(fp);
        const auto csr = PivRequest(device, current.get(), identity);
        const auto id = resume ? devices.at(target).at("id").get<std::string>() :
                        action == "mirror" ? source : RandomId();
        auto dir = root_ / id;
        if (!resume && action != "mirror") {
            PendingCertificate pending(dir);
            auto cert = PivCertificate(csr.get(), slot, ca.get(), signer.get(), id);
            Private::Write(dir / "fullchain.pem", PublicCertificate(cert.get()));
            Private::Write(dir / "request.pem", Pem([&](BIO* bio) { return PEM_write_bio_X509_REQ(bio, csr.get()); }));
            index.at("issued").push_back({{"name", name}, {"id", id}, {"issuedAt", std::time(nullptr)}, {"spkiSha256", fp}});
            pending.Keep();
        }
        auto chain = Chain(Directory(id) / "fullchain.pem");
        const auto* leaf = chain.front().get();
        Check(X509_verify(chain.front().get(), X509_get0_pubkey(ca.get())) == 1 &&
              EVP_PKEY_eq(X509_get0_pubkey(leaf), current.get()) == 1 &&
              X509_cmp_current_time(X509_get0_notAfter(leaf)) > 0);
        if (!resume) {
            devices[target] = {{"identity", identity}, {"slot", slot}, {"serial", serial}, {"role", role}, {"id", id},
                {"spkiSha256", fp}, {"action", action}, {"sourceId", source}, {"status", "pending"}};
            // Preserve a recoverable, revocable issuance before writing hardware.
            Save();
        }
        Check(EVP_PKEY_eq(device.ReadPublic().get(), current.get()) == 1);
        device.Install(Der(chain.front().get()));
        devices[target]["status"] = "active";
        active[name] = id;
        Save();
        return {{"status", "active"}, {"id", id}, {"target", target}, {"role", role}, {"spkiSha256", fp},
                {"certificate", PublicCertificate(chain.front().get())}, {"sourceId", devices[target].at("sourceId")}};
    }
#endif

    Json Command(const std::string& flag, const std::string& value) {
        if (flag == "keyforge-piv") {
#ifdef NOVA_YKPIV
            return Piv(value);
#else
            throw std::runtime_error("Build KeyForge with libykpiv-dev to enable PIV.");
#endif
        }
        if (flag == "keyforge-ca") {
            if (value == "adopt") return Adopt();
            if (value.rfind("reset-", 0) == 0) return Reset(value.substr(6));
            if (value == "fingerprint") return {{"sha256", RootFingerprint(Root().get())}};
            if (value == "init") {
                if (!index.at("revoked").empty() || index.contains("legacyNextSerial") || index.contains("piv"))
                    throw std::runtime_error("Previous authority missing. Restore the complete backup.");
                for (const auto& item : index.at("issued"))
                    Check(item.at("name").get<std::string>().rfind("public/", 0) == 0);
                if (fs::exists(authority_)) throw std::runtime_error("Existing CA preserved.");
                const auto password = password_();
                if (password.size() < 24 || password.size() > 512) throw std::runtime_error("CA password must be 24 to 512 bytes.");
                const auto key = Generate();
                const auto cert = Issue("Celestia Nova Internal CA", RandomId(), key.get(), nullptr, key.get());
                const auto stage = root_ / RandomId();
                PendingCertificate pending(stage);
                Private::Write(stage / "ca.key", PrivateKey(key.get(), password));
                Private::Write(stage / "ca.pem", PublicCertificate(cert.get()));
                fs::rename(stage, authority_);
                pending.Keep();
                Crl();
            } else if (value == "list") return index;
            else if (value == "crl") return {{"crl", Crl()}};
            else if (value != "certificate") throw std::invalid_argument("Expected init, adopt, fingerprint, reset-<sha256>, list, crl or certificate.");
            return {{"certificate", PublicCertificate(Root().get())}};
        }
        if (flag == "keyforge-export" || flag == "keyforge-renew") {
            const auto slash = value.find('/');
            if (slash == std::string::npos) throw std::invalid_argument("Expected scope/hostname.");
            Validate(value.substr(0, slash), value.substr(slash + 1));
            if (flag == "keyforge-renew") Ensure(value.substr(0, slash), value.substr(slash + 1), true);
            const auto id = index.at("active").at(value).get<std::string>();
            Check(!index.at("revoked").contains(id));
            const auto chain = Chain(Directory(id) / "fullchain.pem");
            std::string certificates;
            for (const auto& cert : chain) certificates += PublicCertificate(cert.get());
            return {{"name", value}, {"id", id}, {"certificate", certificates},
                    {"publicKey", Pem([&](BIO* bio) { return PEM_write_bio_PUBKEY(bio, X509_get0_pubkey(chain.front().get())); })}};
        }
        if (flag == "keyforge-revoke") {
            const auto& issued = index.at("issued");
            const auto match = std::find_if(issued.begin(), issued.end(), [&](const Json& item) {
                const auto name = item.at("name").get<std::string>();
                return item.at("id") == value && (name.rfind("internal/", 0) == 0 ||
                        name.rfind("client/", 0) == 0 || name.rfind("piv/", 0) == 0 || name.rfind("legacy/", 0) == 0);
            });
            Check(match != issued.end());
            const auto ca = Root();
            Signer(ca.get());
            // A lost PIV key invalidates every renewal and mirror using that
            // key. Independent credentials on other devices remain usable.
            const auto fingerprint = match->value("spkiSha256", "");
            auto& revoked = index.at("revoked");
            for (const auto& issue : issued) {
                const auto id = issue.at("id").get<std::string>();
                if ((id == value || (!fingerprint.empty() && issue.value("spkiSha256", "") == fingerprint)) &&
                    !revoked.contains(id)) revoked[id] = std::time(nullptr);
            }
            if (index.contains("piv"))
                for (auto& device : index.at("piv"))
                    if (revoked.contains(device.at("id").get<std::string>())) device["status"] = "revoked";
            Save();
            Crl();
            return {{"status", "revoked"}, {"id", value}};
        }
        if (flag != "keyforge-internal" && flag != "keyforge-client" &&
            flag != "keyforge-public" && flag != "keyforge-import")
            throw std::invalid_argument("Unknown certificate action.");
        const std::string scope = flag == "keyforge-internal" ? "internal" :
                                  flag == "keyforge-client" ? "client" : "public";
        const bool import = flag == "keyforge-import";
        Ensure(scope, value, import, import);
        return {{"status", "ready"}, {"name", scope + "/" + value}, {"id", index.at("active").at(scope + "/" + value)}};
    }
};
} // namespace

CertificateFiles ResolveCertificate(const std::string& scope, const std::string& hostname, const CaPassword& password) {
    return Store(password).Ensure(scope, hostname);
}

std::string CertificateCommand(const std::string& flag, const std::string& value, const CaPassword& password) {
    return Store(password).Command(flag, value).dump();
}
} // namespace KeyForge
#endif

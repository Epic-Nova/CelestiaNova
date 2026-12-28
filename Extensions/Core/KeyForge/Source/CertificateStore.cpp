#include "CertificateStore.h"

#ifndef _WIN32
#include "Utils/LocalProcess.h"
#include "Utils/PrivateDirectory.h"
#include "json.hpp"

#include <openssl/err.h>
#include <openssl/pem.h>
#include <openssl/rand.h>
#include <openssl/x509v3.h>

#include <algorithm>
#include <array>
#include <ctime>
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
    if ((scope != "internal" && scope != "public") || host.empty() || host.size() > 253 ||
        host.find('.') == std::string::npos || host.back() == '.' ||
        host.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-.") != std::string::npos ||
        host.find_first_of("abcdefghijklmnopqrstuvwxyz") == std::string::npos)
        throw std::invalid_argument("Expected internal or public and a canonical lowercase DNS hostname.");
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
    Check(digits == 32 && !BN_is_zero(value) && BN_to_ASN1_INTEGER(value, number));
}

Key Generate() {
    Key key(EVP_PKEY_Q_keygen(nullptr, nullptr, "EC", "prime256v1"));
    Check(key != nullptr);
    return key;
}

Cert Issue(const std::string& name, const std::string& id, EVP_PKEY* key, X509* issuer, EVP_PKEY* signingKey) {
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
        extension(NID_ext_key_usage, "serverAuth");
        extension(NID_subject_alt_name, "DNS:" + name);
    }
    Check(X509_sign(cert.get(), signingKey, EVP_sha256()) > 0);
    return cert;
}

void Verify(const std::vector<Cert>& chain, EVP_PKEY* key, const std::string& host, X509* ca) {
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
          X509_STORE_CTX_set_purpose(context.get(), X509_PURPOSE_SSL_SERVER) && X509_verify_cert(context.get()) == 1);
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

    void VerifyServer(const std::vector<Cert>& chain, EVP_PKEY* key, const std::string& host, X509* ca) const {
        Verify(chain, key, host, ca);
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
        const auto ca = scope == "internal" ? Root() : Cert{};
        auto& current = index.at("active");
        if (!force && current.contains(name)) {
            const auto prior = current.at(name).get<std::string>();
            if (index.at("revoked").contains(prior)) throw std::runtime_error("Revoked certificate. Explicit renewal required.");
            const auto dir = Directory(prior);
            const auto chain = Chain(dir / "fullchain.pem");
            auto cutoff = std::time(nullptr) + 14 * 86400;
            if (X509_cmp_time(X509_get0_notAfter(chain.front().get()), &cutoff) > 0) {
                VerifyServer(chain, ReadKey(dir / "privkey.pem").get(), host, ca.get());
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
            const auto cert = Issue(host, id, key.get(), ca.get(), signer.get());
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
        VerifyServer(chain, key.get(), host, ca.get());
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

    Json Command(const std::string& flag, const std::string& value) {
        if (flag == "keyforge-ca") {
            if (value == "init") {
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
            else if (value != "certificate") throw std::invalid_argument("Expected init, list, crl or certificate.");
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
            Check(std::any_of(issued.begin(), issued.end(), [&](const Json& item) {
                return item.at("id") == value && item.at("name").get<std::string>().rfind("internal/", 0) == 0;
            }));
            const auto ca = Root();
            Signer(ca.get());
            if (!index.at("revoked").contains(value)) index.at("revoked")[value] = std::time(nullptr);
            Save();
            Crl();
            return {{"status", "revoked"}, {"id", value}};
        }
        if (flag != "keyforge-internal" && flag != "keyforge-public" && flag != "keyforge-import")
            throw std::invalid_argument("Unknown certificate action.");
        const std::string scope = flag == "keyforge-internal" ? "internal" : "public";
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

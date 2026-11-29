#include "CdnMetadata.h"

#include <algorithm>
#include <stdexcept>
#include <tuple>

#if defined(__linux__)
#include <sqlite3.h>

#include <cerrno>
#include <fcntl.h>
#include <mutex>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace NovaCDN {
namespace {

bool Matches(const PublishedAsset& asset, const BrowseQuery& query, bool publicOnly) {
    const auto& selected = asset.selection;
    return selected.environment == query.environment && selected.deployment == query.deployment &&
        selected.reference.compare(0, query.prefix.size(), query.prefix) == 0 &&
        (!publicOnly || selected.visibility == Visibility::Public);
}

#if defined(__linux__)

constexpr int ApplicationId = 1313031246; // NCDN
constexpr int SchemaVersion = 2;

void Check(int status) {
    if (status != SQLITE_OK) throw std::runtime_error("CDN metadata database operation failed.");
}

void Execute(sqlite3* connection, const char* sql) {
    Check(sqlite3_exec(connection, sql, nullptr, nullptr, nullptr));
}

class Statement {
public:
    Statement(sqlite3* connection, const char* sql) {
        sqlite3_stmt* handle = nullptr;
        const auto result = sqlite3_prepare_v2(connection, sql, -1, &handle, nullptr);
        statement_.reset(handle);
        Check(result);
    }

    Statement& Text(int parameter, const std::string& value) {
        Check(sqlite3_bind_text(statement_.get(), parameter, value.data(), static_cast<int>(value.size()), SQLITE_TRANSIENT));
        return *this;
    }

    Statement& Number(int parameter, std::int64_t value) {
        Check(sqlite3_bind_int64(statement_.get(), parameter, value));
        return *this;
    }

    bool Row() {
        const auto result = sqlite3_step(statement_.get());
        if (result == SQLITE_DONE) return false;
        if (result != SQLITE_ROW) throw std::runtime_error("CDN metadata query failed.");
        return true;
    }

    void Write() {
        if (Row()) throw std::runtime_error("Invalid CDN metadata write result.");
        Check(sqlite3_reset(statement_.get()));
        Check(sqlite3_clear_bindings(statement_.get()));
    }

    std::int64_t Number(int column) const {
        if (sqlite3_column_type(statement_.get(), column) != SQLITE_INTEGER) {
            throw std::runtime_error("Invalid CDN metadata number.");
        }
        return sqlite3_column_int64(statement_.get(), column);
    }

    std::string Text(int column) const {
        if (sqlite3_column_type(statement_.get(), column) != SQLITE_TEXT || sqlite3_column_bytes(statement_.get(), column) > 64) {
            throw std::runtime_error("Invalid CDN metadata value.");
        }
        const auto* value = sqlite3_column_text(statement_.get(), column);
        if (!value) throw std::runtime_error("Invalid CDN metadata text.");
        return {reinterpret_cast<const char*>(value), static_cast<std::size_t>(sqlite3_column_bytes(statement_.get(), column))};
    }

private:
    std::unique_ptr<sqlite3_stmt, decltype(&sqlite3_finalize)> statement_{nullptr, sqlite3_finalize};
};

class Transaction {
public:
    explicit Transaction(sqlite3* connection) : connection_(connection) { Execute(connection_, "BEGIN IMMEDIATE"); }
    ~Transaction() { if (active_) sqlite3_exec(connection_, "ROLLBACK", nullptr, nullptr, nullptr); }
    Transaction(const Transaction&) = delete;
    Transaction& operator=(const Transaction&) = delete;

    void Commit() {
        Execute(connection_, "COMMIT");
        active_ = false;
    }

private:
    sqlite3* connection_;
    bool active_ = true;
};

void RequirePrivateFile(const std::filesystem::path& path, bool optional) {
    struct stat state {};
    if (lstat(path.c_str(), &state) != 0) {
        if (optional && errno == ENOENT) return;
        throw std::runtime_error("CDN metadata state file is unavailable.");
    }
    if (!S_ISREG(state.st_mode) || state.st_uid != geteuid() || (state.st_mode & 0077) != 0 || state.st_nlink != 1) {
        throw std::runtime_error("CDN metadata state file is not private.");
    }
}

std::string DatabasePath(const std::filesystem::path& directory) {
    if (directory.empty()) return ":memory:";
    struct stat state {};
    if (!directory.is_absolute() || lstat(directory.c_str(), &state) != 0 || !S_ISDIR(state.st_mode) ||
        state.st_uid != geteuid() || (state.st_mode & 0077) != 0) {
        throw std::runtime_error("CDN metadata requires a private service-owned state directory.");
    }
    const auto path = directory / "cdn-metadata.sqlite3";
    const auto descriptor = open(path.c_str(), O_WRONLY | O_CLOEXEC | O_NOFOLLOW | O_CREAT | O_EXCL, 0600);
    if (descriptor >= 0) {
        close(descriptor);
    } else if (errno != EEXIST) {
        throw std::runtime_error("CDN metadata state could not be initialized.");
    }
    RequirePrivateFile(path, false);
    RequirePrivateFile(path.string() + "-wal", true);
    RequirePrivateFile(path.string() + "-shm", true);
    RequirePrivateFile(path.string() + "-journal", true);
    return path.string();
}

std::int64_t ReadInteger(sqlite3* connection, const char* query) {
    Statement row(connection, query);
    if (!row.Row()) throw std::runtime_error("CDN metadata integer is unavailable.");
    return row.Number(0);
}

void Migrate(sqlite3* connection, bool durable) {
    Check(sqlite3_busy_timeout(connection, 750));
    Execute(connection, "PRAGMA trusted_schema=OFF; PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL;");
    if (durable) {
        Statement journal(connection, "PRAGMA journal_mode=WAL");
        if (!journal.Row() || journal.Text(0) != "wal") throw std::runtime_error("CDN metadata WAL is unavailable.");
    }
    Transaction transaction(connection);
    const auto version = ReadInteger(connection, "PRAGMA user_version");
    const auto application = ReadInteger(connection, "PRAGMA application_id");
    if (version == 0) {
        if (application != 0 || ReadInteger(connection, "SELECT COUNT(*) FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'") != 0) {
            throw std::runtime_error("Unexpected CDN metadata database.");
        }
        Execute(connection, R"sql(
            PRAGMA application_id=1313031246;
            CREATE TABLE publications (pin TEXT PRIMARY KEY, sequence INTEGER NOT NULL UNIQUE) WITHOUT ROWID;
            CREATE TABLE assets (
                pin TEXT NOT NULL REFERENCES publications(pin) ON DELETE CASCADE, id TEXT NOT NULL,
                reference TEXT NOT NULL, version TEXT NOT NULL, environment TEXT NOT NULL, deployment TEXT NOT NULL,
                visibility INTEGER NOT NULL CHECK(visibility BETWEEN 0 AND 2), sha256 TEXT NOT NULL,
                size INTEGER NOT NULL CHECK(size >= 0), content_type TEXT NOT NULL, PRIMARY KEY(pin, id)
            ) WITHOUT ROWID;
            PRAGMA user_version=1;
        )sql");
    } else if (application != ApplicationId || version < 1 || version > SchemaVersion) {
        throw std::runtime_error("Unsupported CDN metadata schema.");
    }
    if (version < 2) {
        Execute(connection, R"sql(
            ALTER TABLE publications ADD COLUMN asset_count INTEGER NOT NULL DEFAULT 0 CHECK(asset_count BETWEEN 0 AND 4096);
            UPDATE publications SET asset_count = (SELECT count(*) FROM assets WHERE assets.pin = publications.pin);
            CREATE INDEX assets_browse ON assets(pin, environment, deployment, reference, version, id);
            PRAGMA user_version=2;
        )sql");
    }
    transaction.Commit();
}

void Import(sqlite3* connection, const std::string& pin, const CdnIndex& index) {
    Transaction transaction(connection);
    {
        Statement existing(connection, "SELECT asset_count FROM publications WHERE pin=?");
        if (existing.Text(1, pin).Row()) {
            if (existing.Number(0) != static_cast<std::int64_t>(index.Assets().size())) {
                throw std::runtime_error("CDN metadata pin does not match the published count.");
            }
            transaction.Commit();
            return;
        }
    }
    Statement publication(connection, "INSERT INTO publications(pin, sequence, asset_count) "
        "VALUES(?, (SELECT coalesce(max(sequence),0) + 1 FROM publications), ?)");
    publication.Text(1, pin).Number(2, static_cast<std::int64_t>(index.Assets().size())).Write();
    Statement asset(connection, "INSERT INTO assets VALUES(?,?,?,?,?,?,?,?,?,?)");
    for (const auto& [id, item] : index.Assets()) {
        const auto& selection = item.selection;
        asset.Text(1, pin).Text(2, id).Text(3, selection.reference).Text(4, selection.version)
            .Text(5, selection.environment).Text(6, selection.deployment).Number(7, static_cast<int>(selection.visibility))
            .Text(8, item.sha256).Number(9, static_cast<std::int64_t>(item.bytes)).Text(10, item.contentType).Write();
    }
    Execute(connection, "DELETE FROM publications WHERE sequence NOT IN "
        "(SELECT sequence FROM publications ORDER BY sequence DESC LIMIT 4)");
    transaction.Commit();
}

#endif

} // namespace

struct CdnMetadata::Database {
#if defined(__linux__)
    std::unique_ptr<sqlite3, decltype(&sqlite3_close_v2)> connection{nullptr, sqlite3_close_v2};
    std::mutex mutex;
#endif
};

CdnMetadata::CdnMetadata(const std::filesystem::path& directory, const std::string& pin, const CdnIndex& index)
    : database_(std::make_unique<Database>()), pin_(pin), index_(index) {
#if defined(__linux__)
    sqlite3* connection = nullptr;
    const auto path = DatabasePath(directory);
    const auto status = sqlite3_open_v2(path.c_str(), &connection,
        SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_NOMUTEX | SQLITE_OPEN_NOFOLLOW, nullptr);
    database_->connection.reset(connection);
    Check(status);
    Migrate(connection, !directory.empty());
    Import(connection, pin_, index_);
#else
    if (!directory.empty()) throw std::runtime_error("Durable CDN metadata requires Linux.");
#endif
}

CdnMetadata::~CdnMetadata() = default;

std::vector<const PublishedAsset*> CdnMetadata::Candidates(const BrowseQuery& query, bool publicOnly) const {
    std::vector<const PublishedAsset*> result;
#if defined(__linux__)
    std::lock_guard lock(database_->mutex);
    std::string upper = query.prefix;
    ++upper.back();
    const auto sql = publicOnly
        ? "SELECT id FROM assets WHERE pin=? AND environment=? AND deployment=? AND reference>=? AND reference<? AND visibility=0 ORDER BY reference,version,id LIMIT 4096"
        : "SELECT id FROM assets WHERE pin=? AND environment=? AND deployment=? AND reference>=? AND reference<? ORDER BY reference,version,id LIMIT 4096";
    Statement rows(database_->connection.get(), sql);
    rows.Text(1, pin_).Text(2, query.environment).Text(3, query.deployment).Text(4, query.prefix).Text(5, upper);
    while (rows.Row()) {
        const auto* candidate = index_.FindId(rows.Text(0));
        if (!candidate || !Matches(*candidate, query, publicOnly)) throw std::runtime_error("Invalid CDN metadata index entry.");
        result.push_back(candidate);
    }
#else
    for (const auto& [id, candidate] : index_.Assets()) {
        if (Matches(candidate, query, publicOnly)) result.push_back(&candidate);
    }
    std::sort(result.begin(), result.end(), [](const PublishedAsset* left, const PublishedAsset* right) {
        return std::tie(left->selection.reference, left->selection.version, left->id) <
            std::tie(right->selection.reference, right->selection.version, right->id);
    });
#endif
    return result;
}

} // namespace NovaCDN

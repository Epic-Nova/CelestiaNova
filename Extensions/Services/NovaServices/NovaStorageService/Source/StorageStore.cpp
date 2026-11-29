#include "StorageStore.h"

#if defined(__linux__)
#include <sqlite3.h>

#include <cerrno>
#include <fcntl.h>
#include <mutex>
#include <sys/stat.h>
#include <unistd.h>

namespace NovaStorage {
namespace {

constexpr auto DatabaseFile = "storage.sqlite3";
constexpr int DatabaseSchemaVersion = 2;

void RequirePrivateFile(const std::filesystem::path& path, bool required) {
    struct stat info {};
    if (lstat(path.c_str(), &info) != 0) {
        if (!required && errno == ENOENT) return;
        throw std::runtime_error("Storage state file is unavailable.");
    }
    if (!S_ISREG(info.st_mode) || info.st_uid != geteuid() || (info.st_mode & 0077) != 0 ||
        info.st_nlink != 1) {
        throw std::runtime_error("Storage state file is not private.");
    }
}

std::filesystem::path StateFile(const std::filesystem::path& directory) {
    struct stat info {};
    if (!directory.is_absolute() || lstat(directory.c_str(), &info) != 0 ||
        !S_ISDIR(info.st_mode) || info.st_uid != geteuid() || (info.st_mode & 0077) != 0) {
        throw std::runtime_error("Storage requires a private, service-owned state directory.");
    }
    const auto path = directory / DatabaseFile;
    const auto file = open(path.c_str(), O_WRONLY | O_CLOEXEC | O_NOFOLLOW | O_CREAT | O_EXCL, 0600);
    if (file >= 0) {
        close(file);
    } else if (errno != EEXIST) {
        throw std::runtime_error("Storage state file could not be initialized.");
    }
    RequirePrivateFile(path, true);
    RequirePrivateFile(path.string() + "-wal", false);
    RequirePrivateFile(path.string() + "-shm", false);
    RequirePrivateFile(path.string() + "-journal", false);
    return path;
}

[[noreturn]] void DatabaseError(int status) {
    const auto primaryCode = status & 0xff;
    if (primaryCode == SQLITE_BUSY || primaryCode == SQLITE_LOCKED) {
        throw Fault(503, "storage_busy");
    }
    throw std::runtime_error("Storage database operation failed.");
}

void Check(int status) {
    if (status != SQLITE_OK) DatabaseError(status);
}

void Execute(sqlite3* database, const char* statement) {
    Check(sqlite3_exec(database, statement, nullptr, nullptr, nullptr));
}

class Statement {
public:
    Statement(sqlite3* database, const char* sql) {
        sqlite3_stmt* statement = nullptr;
        const auto status = sqlite3_prepare_v2(database, sql, -1, &statement, nullptr);
        statement_.reset(statement);
        Check(status);
    }

    Statement& Text(int parameter, const std::string& value) {
        Check(sqlite3_bind_text(statement_.get(), parameter, value.data(), static_cast<int>(value.size()),
            SQLITE_TRANSIENT));
        return *this;
    }

    Statement& Number(int parameter, std::int64_t value) {
        Check(sqlite3_bind_int64(statement_.get(), parameter, value));
        return *this;
    }

    bool Row() {
        const auto status = sqlite3_step(statement_.get());
        if (status == SQLITE_DONE) return false;
        if (status != SQLITE_ROW) DatabaseError(status);
        return true;
    }

    void Write() {
        if (Row()) throw std::runtime_error("Storage write returned unexpected data.");
    }

    std::int64_t Number(int column) {
        if (sqlite3_column_type(statement_.get(), column) != SQLITE_INTEGER) {
            throw std::runtime_error("Storage record contains an invalid integer.");
        }
        const auto value = sqlite3_column_int64(statement_.get(), column);
        if (value < 0 || value > MaximumInteger) throw std::runtime_error("Storage integer is outside its range.");
        return value;
    }

    std::string Text(int column) {
        if (sqlite3_column_type(statement_.get(), column) != SQLITE_TEXT) {
            throw std::runtime_error("Storage record contains invalid text.");
        }
        const auto* value = sqlite3_column_text(statement_.get(), column);
        const auto size = sqlite3_column_bytes(statement_.get(), column);
        if (!value || size < 0 || size > static_cast<int>(MaximumValueBytes)) {
            throw std::runtime_error("Storage text is outside its range.");
        }
        return {reinterpret_cast<const char*>(value), static_cast<std::size_t>(size)};
    }

private:
    std::unique_ptr<sqlite3_stmt, decltype(&sqlite3_finalize)> statement_{nullptr, sqlite3_finalize};
};

class WriteTransaction {
public:
    explicit WriteTransaction(sqlite3* database) : database_(database) {
        Execute(database_, "BEGIN IMMEDIATE");
    }
    ~WriteTransaction() {
        if (active_) sqlite3_exec(database_, "ROLLBACK", nullptr, nullptr, nullptr);
    }
    WriteTransaction(const WriteTransaction&) = delete;
    WriteTransaction& operator=(const WriteTransaction&) = delete;

    void Commit() {
        Execute(database_, "COMMIT");
        active_ = false;
    }

private:
    sqlite3* database_;
    bool active_ = true;
};

void Initialize(sqlite3* database) {
    Check(sqlite3_busy_timeout(database, 750));
    Execute(database, "PRAGMA foreign_keys=ON; PRAGMA trusted_schema=OFF;");
    const auto mode = [] (sqlite3* connection) {
        Statement journal(connection, "PRAGMA journal_mode=WAL");
        return journal.Row() && journal.Text(0) == "wal";
    };
    if (!mode(database)) throw std::runtime_error("Storage WAL mode is unavailable.");
    Execute(database, "PRAGMA synchronous=FULL");

    WriteTransaction begin(database);
    const auto version = [] (sqlite3* connection) {
        Statement versionQuery(connection, "PRAGMA user_version");
        if (!versionQuery.Row()) throw std::runtime_error("Storage schema version is unavailable.");
        return versionQuery.Number(0);
    }(database);
    if (version == DatabaseSchemaVersion) {
        begin.Commit();
        return;
    }
    if (version == 1) {
        Execute(database, R"sql(
            ALTER TABLE grants ADD COLUMN definition_ref TEXT NOT NULL DEFAULT '';
            ALTER TABLE grants ADD COLUMN definition_version TEXT NOT NULL DEFAULT '';
            ALTER TABLE grants ADD COLUMN definition_sha256 TEXT NOT NULL DEFAULT '';
            PRAGMA user_version=2;
        )sql");
        begin.Commit();
        return;
    }
    if (version != 0) throw std::runtime_error("Storage schema version is unsupported.");
    {
        Statement tables(database, "SELECT COUNT(*) FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'");
        if (!tables.Row() || tables.Number(0) != 0) throw std::runtime_error("Storage state has an unknown schema.");
    }
    Execute(database, R"sql(
        CREATE TABLE objects (
            application_id TEXT NOT NULL, account_id TEXT NOT NULL, object_key TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK(revision > 0), value_json TEXT NOT NULL,
            PRIMARY KEY (application_id, account_id, object_key)
        ) WITHOUT ROWID;
        CREATE TABLE inventory (
            application_id TEXT NOT NULL, account_id TEXT NOT NULL, item_id TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK(quantity > 0), revision INTEGER NOT NULL CHECK(revision > 0),
            PRIMARY KEY (application_id, account_id, item_id)
        ) WITHOUT ROWID;
        CREATE TABLE grants (
            application_id TEXT NOT NULL, shard_id TEXT NOT NULL, grant_id TEXT NOT NULL,
            account_id TEXT NOT NULL, item_id TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity > 0),
            balance INTEGER NOT NULL CHECK(balance > 0), revision INTEGER NOT NULL CHECK(revision > 0),
            definition_ref TEXT NOT NULL, definition_version TEXT NOT NULL, definition_sha256 TEXT NOT NULL,
            PRIMARY KEY (application_id, shard_id, grant_id)
        ) WITHOUT ROWID;
        PRAGMA user_version=2;
    )sql");
    begin.Commit();
}

std::int64_t Advance(std::int64_t value, std::int64_t change) {
    if (change <= 0 || value > MaximumInteger - change) {
        throw Fault(409, "storage_limit_reached");
    }
    return value + change;
}

std::optional<GrantReceipt> PreviousGrant(sqlite3* connection, const GrantRequest& input) {
    Statement lookup(connection, "SELECT account_id,item_id,quantity,balance,revision,"
        "definition_ref,definition_version,definition_sha256 FROM grants WHERE application_id=? AND shard_id=? AND grant_id=?");
    if (!lookup.Text(1, input.target.application).Text(2, input.target.shard).Text(3, input.grant).Row()) {
        return std::nullopt;
    }
    if (lookup.Text(0) != input.target.account || lookup.Text(1) != input.item ||
        lookup.Number(2) != input.quantity) {
        throw Fault(409, "idempotency_conflict");
    }
    GrantReceipt receipt{lookup.Number(3), lookup.Number(4), std::nullopt};
    DefinitionStamp definition{lookup.Text(5), lookup.Text(6), lookup.Text(7)};
    if (!definition.reference.empty()) {
        if (definition.version.empty() || definition.sha256.size() != 64) {
            throw std::runtime_error("Storage contains an invalid definition stamp.");
        }
        receipt.definition = std::move(definition);
    } else if (!definition.version.empty() || !definition.sha256.empty()) {
        throw std::runtime_error("Storage contains a partial definition stamp.");
    }
    return receipt;
}

} // namespace

struct Store::Database {
    std::unique_ptr<sqlite3, decltype(&sqlite3_close_v2)> connection{nullptr, sqlite3_close_v2};
    std::mutex mutex;

    explicit Database(const std::filesystem::path& directory) {
        sqlite3* raw = nullptr;
        const auto path = StateFile(directory);
        const auto status = sqlite3_open_v2(path.c_str(), &raw,
            SQLITE_OPEN_READWRITE | SQLITE_OPEN_FULLMUTEX | SQLITE_OPEN_NOFOLLOW, nullptr);
        connection.reset(raw);
        Check(status);
        Initialize(connection.get());
    }
};

Store::Store(const std::filesystem::path& directory) : database_(std::make_unique<Database>(directory)) {}
Store::~Store() = default;

std::optional<ObjectRecord> Store::Read(const ObjectRequest& input) {
    std::lock_guard<std::mutex> lock(database_->mutex);
    Statement read(database_->connection.get(),
        "SELECT revision,value_json FROM objects WHERE application_id=? AND account_id=? AND object_key=?");
    read.Text(1, input.target.application).Text(2, input.target.account).Text(3, input.key);
    if (!read.Row()) return std::nullopt;
    try {
        return ObjectRecord{read.Number(0), ParseJson(read.Text(1), MaximumValueBytes)};
    } catch (const Fault&) {
        throw std::runtime_error("Storage contains an invalid object.");
    }
}

ObjectRecord Store::Write(const WriteRequest& input) {
    const auto value = input.value.dump();
    if (value.size() > MaximumValueBytes) throw Fault(413, "object_too_large");
    const auto& object = input.object;
    std::lock_guard<std::mutex> lock(database_->mutex);
    auto* connection = database_->connection.get();
    WriteTransaction transaction(connection);
    std::int64_t revision = 0;
    {
        Statement read(connection, "SELECT revision FROM objects WHERE application_id=? AND account_id=? AND object_key=?");
        if (read.Text(1, object.target.application).Text(2, object.target.account).Text(3, object.key).Row()) {
            revision = read.Number(0);
        }
    }
    if (revision != input.expectedRevision) throw Fault(409, "revision_conflict");
    revision = Advance(revision, 1);
    Statement update(connection, "INSERT INTO objects(application_id,account_id,object_key,revision,value_json)"
        " VALUES(?,?,?,?,?) ON CONFLICT(application_id,account_id,object_key) DO UPDATE"
        " SET revision=excluded.revision,value_json=excluded.value_json");
    update.Text(1, object.target.application).Text(2, object.target.account).Text(3, object.key)
        .Number(4, revision).Text(5, value).Write();
    transaction.Commit();
    return {revision, input.value};
}

std::optional<GrantReceipt> Store::ReplayGrant(const GrantRequest& input) {
    std::lock_guard<std::mutex> lock(database_->mutex);
    return PreviousGrant(database_->connection.get(), input);
}

GrantReceipt Store::Grant(const GrantRequest& input, std::optional<DefinitionStamp> definition) {
    std::lock_guard<std::mutex> lock(database_->mutex);
    auto* connection = database_->connection.get();
    WriteTransaction transaction(connection);
    if (const auto prior = PreviousGrant(connection, input)) {
        transaction.Commit();
        return *prior;
    }
    GrantReceipt next{0, 0, std::move(definition)};
    {
        Statement balance(connection, "SELECT quantity,revision FROM inventory"
            " WHERE application_id=? AND account_id=? AND item_id=?");
        if (balance.Text(1, input.target.application).Text(2, input.target.account).Text(3, input.item).Row()) {
            next.balance = balance.Number(0);
            next.revision = balance.Number(1);
        }
    }
    next.balance = Advance(next.balance, input.quantity);
    next.revision = Advance(next.revision, 1);
    Statement update(connection, "INSERT INTO inventory(application_id,account_id,item_id,quantity,revision)"
        " VALUES(?,?,?,?,?) ON CONFLICT(application_id,account_id,item_id) DO UPDATE"
        " SET quantity=excluded.quantity,revision=excluded.revision");
    update.Text(1, input.target.application).Text(2, input.target.account).Text(3, input.item)
        .Number(4, next.balance).Number(5, next.revision).Write();
    Statement record(connection, "INSERT INTO grants(application_id,shard_id,grant_id,account_id,item_id,"
        "quantity,balance,revision,definition_ref,definition_version,definition_sha256) VALUES(?,?,?,?,?,?,?,?,?,?,?)");
    const auto fields = next.definition.value_or(DefinitionStamp{});
    record.Text(1, input.target.application).Text(2, input.target.shard).Text(3, input.grant)
        .Text(4, input.target.account).Text(5, input.item).Number(6, input.quantity)
        .Number(7, next.balance).Number(8, next.revision)
        .Text(9, fields.reference).Text(10, fields.version).Text(11, fields.sha256).Write();
    transaction.Commit();
    return next;
}

} // namespace NovaStorage
#endif

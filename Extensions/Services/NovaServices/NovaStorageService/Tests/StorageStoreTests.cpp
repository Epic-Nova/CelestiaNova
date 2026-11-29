#include "StorageStore.h"

#include <atomic>
#include <cstdlib>
#include <iostream>
#include <system_error>
#include <thread>

namespace {

using namespace NovaStorage;

const Target AccountA{"game.fixture", "aaaaaaaa-1111-4111-8111-000000000001", "bbbbbbbb-1111-4111-8111-000000000002"};
const Target AccountB{"game.fixture", AccountA.application, "bbbbbbbb-1111-4111-8111-000000000003"};

void Expect(bool value, const char* message) {
    if (!value) throw std::runtime_error(message);
}

template <class Test>
void ExpectFault(int status, std::string_view reason, Test test) {
    try {
        test();
    } catch (const Fault& error) {
        Expect(error.status == status && error.what() == reason, "Unexpected storage error code.");
        return;
    }
    throw std::runtime_error("Expected storage operation to fail.");
}

class TemporaryDirectory {
public:
    TemporaryDirectory() {
        auto pattern = (std::filesystem::temp_directory_path() / "nova-storage-test.XXXXXX").string();
        const auto* path = mkdtemp(pattern.data());
        if (!path) throw std::runtime_error("Unable to create temporary storage state.");
        path_ = path;
    }
    ~TemporaryDirectory() {
        std::error_code ignored;
        std::filesystem::remove_all(path_, ignored);
    }
    const std::filesystem::path& Path() const { return path_; }

private:
    std::filesystem::path path_;
};

void TestProtocol() {
    Json write{{"schema_version", 1}, {"application_id", AccountA.application}, {"account_id", AccountA.account},
        {"shard_id", AccountA.shard}, {"object_key", "profile.latest"}, {"expected_revision", 0}, {"value", nullptr}};
    Expect(ParseWrite(write).value.is_null(), "Null must remain a valid application value.");
    write["schema_version"] = 2;
    ExpectFault(400, "unsupported_schema", [&] { ParseWrite(write); });
    write["schema_version"] = 1;
    write["expected_revision"] = MaximumInteger + 1;
    ExpectFault(400, "invalid_request", [&] { ParseWrite(write); });
    ExpectFault(400, "invalid_json", [] { ParseJson(R"({"a":1,"a":2})"); });
    ExpectFault(400, "invalid_json", [] { ParseJson(std::string(18, '[') + "0" + std::string(18, ']')); });
    ExpectFault(413, "request_too_large", [] { ParseJson(std::string(MaximumRequestBytes + 1, 'a')); });
    Expect(IsBearer("eyJfixture.payload.signature") && !IsBearer("a.b.c.d") && !IsBearer("a.b.\n"),
        "Unexpected bearer format checks.");
}

void TestStore(const std::filesystem::path& directory) {
    const ObjectRequest first{AccountA, "profile.latest"};
    const ObjectRequest second{AccountB, "profile.latest"};
    const GrantRequest initial{AccountA, "event:42", "stack:item", 5};
    {
        Store store(directory);
        Expect(!store.Read(first), "A new object must not exist.");
        Expect(store.Write({first, 0, Json{{"level", 1}}}).revision == 1, "Create must start at revision 1.");
        Expect(!store.Read(second), "Objects must not cross accounts.");
        ExpectFault(409, "revision_conflict", [&] { store.Write({first, 0, nullptr}); });
        Expect(store.Write({first, 1, Json{{"level", 2}}}).revision == 2, "Matched update must advance revision.");
        Expect(store.Grant(initial).balance == 5, "A first grant must credit the item.");
        Expect(store.Grant(initial).revision == 1, "A replay must return its original receipt.");
        auto different = initial;
        different.target = AccountB;
        ExpectFault(409, "idempotency_conflict", [&] { store.Grant(different); });
    }
    {
        Store store(directory);
        Store other(directory);
        const auto object = store.Read(first);
        Expect(object && object->revision == 2 && object->value.at("level") == 2,
            "An object must survive reopening the database.");
        Expect(store.Grant(initial).balance == 5, "A receipt must survive reopening the database.");
        const GrantRequest concurrent{AccountA, "event:43", initial.item, 2};
        std::atomic<unsigned> passed{0};
        auto replay = [&](Store& writer) {
            try {
                const auto result = writer.Grant(concurrent);
                if (result.balance == 7 && result.revision == 2) ++passed;
            } catch (...) {}
        };
        std::thread a(replay, std::ref(store));
        std::thread b(replay, std::ref(other));
        a.join();
        b.join();
        Expect(passed == 2, "Two concurrent calls must receive the same persisted receipt.");
        Expect(store.Grant({AccountA, "event:44", initial.item, 1}).balance == 8,
            "Concurrent replay must credit the item once.");
        const GrantRequest large{AccountB, "event:45", initial.item, MaximumInteger};
        Expect(store.Grant(large).balance == MaximumInteger, "The maximum safe balance must serialize exactly.");
        ExpectFault(409, "storage_limit_reached", [&] {
            store.Grant({AccountB, "event:46", initial.item, 1});
        });
        Expect(store.Grant(large).balance == MaximumInteger, "Failed grant must not alter prior receipts.");
    }
}

} // namespace

int main() {
    try {
        TestProtocol();
        TestStore(TemporaryDirectory{}.Path());
        return EXIT_SUCCESS;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return EXIT_FAILURE;
    }
}

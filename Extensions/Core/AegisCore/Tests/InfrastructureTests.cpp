#include "InfrastructureDashboard.h"

#include <openssl/evp.h>

#include <filesystem>
#include <fstream>
#include <iostream>

#ifndef _WIN32
#include <sys/stat.h>
#include <unistd.h>
#endif

using namespace AegisDashboard;
using namespace AegisDashboard::Infrastructure;
namespace fs = std::filesystem;

void Check(bool valid) {
    if (!valid) throw std::runtime_error("Dashboard check failed.");
}
template <typename F> void Reject(F operation) {
    try { operation(); }
    catch (const std::exception&) { return; }
    throw std::runtime_error("Unsafe dashboard input accepted.");
}
Json Artifact(const std::string& filename, const std::string& body) {
    std::string data(4 * ((body.size() + 2) / 3) + 1, '\0');
    const int count = EVP_EncodeBlock(reinterpret_cast<unsigned char*>(data.data()),
        reinterpret_cast<const unsigned char*>(body.data()), static_cast<int>(body.size()));
    data.resize(count);
    return {{"filename", filename}, {"data", data}};
}

int main() {
    const auto sample = ParseJson(R"({
        "schema_version":1,"environment":"test","deployment":"local","term":1,"revision":7,
        "networks":[{"id":"first","label":"Example","party":"first","owner":"Operator"}],
        "sections":[{"id":"gateways","label":"Gateways"},
                    {"id":"vpn","label":"VPN profiles","description":"Personal devices",
                     "state":"empty","empty":"No profiles assigned."}],
        "resources":[{"id":"mesh:auth:blue","network":"first","section":"gateways","name":"Auth",
            "kind":"API","status":"healthy","detail":"Two routes",
            "attributes":[{"label":"Weight","value":"55"}],
            "actions":[{"id":"weight","label":"Set weight","fields":[
                {"id":"weight","label":"Weight","type":"number","required":true,"min":1,"max":100},
                {"id":"mode","label":"Mode","type":"select","options":["blue","green"],"value":"green"},
                {"id":"reason","label":"Reason","type":"textarea","min":1,"max":10}
            ]}]}]})");
    Inventory snapshot;
    auto first = sample;
    first["next_cursor"] = 1u;
    snapshot.Append(first);
    auto second = sample;
    second["resources"][0]["id"] = "mesh:auth:green";
    snapshot.Append(second);
    Check(!snapshot.cursor && snapshot.resources.size() == 2);
    Check(snapshot.sections.size() == 2 && snapshot.sections[1].empty == "No profiles assigned.");
    Check(snapshot.networks.size() == 1 && snapshot.networks[0].first == "first");
    auto emptyPage = sample;
    emptyPage["resources"] = Json::array();
    Inventory empty;
    empty.Append(emptyPage);
    Check(empty.resources.empty() && empty.sections.size() == 2 && empty.sections[1].id == "vpn");
    auto invalidMenu = emptyPage;
    invalidMenu["sections"][1]["description"] = "Unsafe\x1b[2J";
    Reject([&] { Inventory{}.Append(invalidMenu); });
    invalidMenu = emptyPage;
    invalidMenu["sections"][1]["state"] = "hidden";
    Reject([&] { Inventory{}.Append(invalidMenu); });
    auto scope = sample;
    scope["resources"][0]["network"] = "unlisted";
    Reject([&] { Inventory{}.Append(scope); });
    scope = first;
    scope["next_cursor"] = 2u;
    Reject([&] { Inventory{}.Append(scope); });
    for (const auto* field : {"networks","sections","environment","deployment","term","revision"}) {
        Inventory pages;
        pages.Append(first);
        auto different = second;
        if (std::string(field) == "networks" || std::string(field) == "sections")
            different[field][0]["label"] = "Changed";
        else different[field] = 9u;
        Reject([&] { pages.Append(different); });
    }
    auto secure = sample;
    secure["sections"][1]["state"] = "ready";
    auto& device = secure["resources"][0];
    device["id"] = "key:demo";
    device["section"] = "vpn";
    device["actions"] = ParseJson(R"([{"id":"download","label":"Download .conf","download":true,
        "fields":[{"id":"otp","label":"Two-factor code","type":"secret","required":true}]}])");
    Inventory profiles;
    profiles.Append(secure);
    const auto& vpn = profiles.resources.at(0);
    const auto& download = vpn.actions.at(0);
    Check(Submission(vpn, download, {"012345"})["op"] == "download");
    for (const auto* otp : {"","short","12345","1234567","12345a"})
        Reject([&] { Submission(vpn, download, {otp}); });
    auto& secret = device["actions"][0]["fields"][0];
    secret["value"] = "123456";
    Reject([&] { Inventory{}.Append(secure); });
    secret.erase("value");
    secret["type"] = "text";
    Reject([&] { Inventory{}.Append(secure); });
    secret["type"] = "secret";
    device["actions"][0]["download"] = false;
    Reject([&] { Inventory{}.Append(secure); });
    device["actions"][0]["download"] = true;
    device["section"] = "gateways";
    Reject([&] { Inventory{}.Append(secure); });
    const auto& item = snapshot.resources[0];
    const auto& action = item.actions[0];
    const auto body = Submission(item, action, {"25", "blue", "test"});
    Check(body.at("inputs").at("weight") == "25" && body.at("op") == "prepare");
    for (const auto& weight : {"", "0", "101", "1.5", "+2", "3e1", "3 "})
        Reject([&] { Submission(item, action, {weight, "blue", "test"}); });
    Reject([&] { Submission(item, action, {"25", "red", "test"}); });
    Reject([&] { Submission(item, action, {"25", "blue", "too long for input"}); });
    Reject([&] { snapshot.Append(second); });
    auto changed = sample;
    changed["resources"][0]["name"] = "unsafe\x1b[2J";
    Reject([&] { Inventory{}.Append(changed); });
    for (const auto* type : {"script", "secret", "archive"}) {
        changed = sample;
        changed["resources"][0]["actions"][0]["fields"][1]["type"] = type;
        Reject([&] { Inventory{}.Append(changed); });
    }
    const auto ticket = std::string(43, 'y');
    Json review{{"preview", "Set weight to 25"}, {"ticket", ticket}, {"expires_in", 30}};
    Check(ReadReview(review).ticket == ticket);
    review["expires_in"] = 3600;
    Reject([&] { ReadReview(review); });
    Check(Error(409).find("Reload") != std::string::npos);
    Check(Error(401).find("Sign in again") != std::string::npos);
    Core::SecureHttpsResponse limit;
    limit.transportSucceeded = true;
    limit.statusCode = 429;
    limit.contentType = "application/json; charset=utf-8";
    limit.body = R"({"version":1,"schema_version":1,"error":{"code":"rate_limited"}})";
    Check(UploadBackoffSeconds(limit, 0) == 1 && UploadBackoffSeconds(limit, 1) == 2);
    Check(!UploadBackoffSeconds(limit, 2));
    limit.transportSucceeded = false;
    Check(!UploadBackoffSeconds(limit, 0));
    limit.transportSucceeded = true;
    limit.statusCode = 503;
    Check(!UploadBackoffSeconds(limit, 0));
    limit.statusCode = 429;
    for (const auto* body : {"", "invalid", R"({"error":"rate_limited"})",
            R"({"version":1,"schema_version":1,"error":{"code":"busy"}})"}) {
        limit.body = body;
        Check(!UploadBackoffSeconds(limit, 0));
    }
    Check(!IsControlBody(std::string(2049, 'a')) && !IsControlBody(""));
    Check(!IsControlBody(Json{{"action", "dashboard"}, {"op", "prepare"}, {"data", std::string(2048, 'x')}}.dump()));
    Check(!IsControlBody(Json{{"action", "dashboard"}, {"op", "upload"}, {"data", std::string(16384, 'x')}}.dump()));

#ifndef _WIN32
    char scratch[] = "/tmp/celestia-dashboard-test-XXXXXX";
    Check(::mkdtemp(scratch) && setenv("HOME", scratch, 1) == 0);
    const fs::path home = scratch;
    const auto site = home / "index.html";
    std::ofstream(site) << std::string(10752, 'a') << "b";
    auto file = Archive::Read(site.string());
    Check(IsDigest(file.digest) && file.data.size() == 10753);
    Check(IsControlBody(file.Chunk("site:example.test").dump()));
    Reject([&] { file.Advance(Json{{"offset", 1u}}); });
    file.Advance(Json{{"offset", 10752u}});
    auto chunk = file.Chunk("site:example.test");
    Check(chunk.at("offset") == 10752 && chunk.at("data") == "Yg==");
    Reject([&] { file.Advance(Json{{"offset", 10753u}, {"artifact", std::string(64, '0')}}); });
    file.Advance(Json{{"offset", 10753u}, {"artifact", file.digest}});
    Reject([&] { file.Chunk("site:example.test"); });
    fs::create_symlink(site, home / "link.zip");
    Reject([&] { Archive::Read((home / "link.zip").string()); });
    fs::resize_file(site, 16 * 1024 * 1024 + 1);
    Reject([&] { Archive::Read(site.string()); });
    const auto profile = "[Interface]\nAddress = 10.77.1.2/32\nPrivateKey = " + std::string(43, 'a') +
        "=\n\n[Peer]\nPublicKey = " + std::string(43, 'b') + "=\nEndpoint = vpn.example.test:51820\nAllowedIPs = 10.77.1.1/32\n";
    for (const auto* name : {"../stolen.conf", "/tmp/bad.conf", "x.cmd", "COM1.conf", "x.pem"}) {
        auto unsafe = Artifact(name, profile);
        Reject([&] { SaveArtifact(unsafe); });
    }
    auto invalid = Artifact("panel.pem", "-----BEGIN PRIVATE KEY-----\nAAA=\n-----END PRIVATE KEY-----\n");
    Reject([&] { SaveArtifact(invalid); });
    auto hook = Artifact("evil.conf", profile + "PostUp = bad\n");
    Reject([&] { SaveArtifact(hook); });
    auto data = Artifact("mail.conf", profile);
    const auto target = home / "CelestiaDownloads" / "mail.conf";
    fs::create_directory_symlink(home, target.parent_path());
    Reject([&] { SaveArtifact(data); });
    fs::remove(target.parent_path());
    data = Artifact("mail.conf", profile);
    Check(SaveArtifact(data) == "mail.conf");
    struct stat status{};
    Check(::stat(target.c_str(), &status) == 0 && (status.st_mode & 0777) == 0600);
    data = Artifact("mail.conf", profile);
    Reject([&] { SaveArtifact(data); });
    const std::ifstream existing(target);
    std::ostringstream bytes;
    bytes << existing.rdbuf();
    Check(bytes.str() == profile);
    fs::remove_all(home);
#endif
    std::cout << "Dashboard schema, commands, uploads and download protections passed.\n";
}

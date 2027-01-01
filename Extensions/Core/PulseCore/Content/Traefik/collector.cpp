// Run in Traefik's network namespace. No host ports, Docker API, secrets or
// network-selected scrape URLs. The output mount contains one PulseCore store.
#include "TelemetryStore.h"
#include "TraefikTelemetry.h"

#include <curl/curl.h>
#include <chrono>
#include <filesystem>
#include <fcntl.h>
#include <iostream>
#include <memory>
#include <sys/file.h>
#include <sys/stat.h>
#include <thread>

namespace {
using namespace std::chrono;
using namespace PulseCore;

size_t Append(char* data, size_t size, size_t items, void* context) {
    auto& out = *static_cast<std::string*>(context);
    const auto bytes = size * items;
    if (bytes > 2097152 - out.size()) return 0;
    try {
        out.append(data, bytes);
        return bytes;
    } catch (...) {
        return 0;
    }
}

std::string Scrape() {
    std::string body;
    std::unique_ptr<CURL, decltype(&curl_easy_cleanup)> http(curl_easy_init(), curl_easy_cleanup);
    auto* handle = http.get();
    long status = 0;
    if (!handle ||
        curl_easy_setopt(handle, CURLOPT_URL, "http://127.0.0.1:8082/metrics") ||
        curl_easy_setopt(handle, CURLOPT_PROXY, "") ||
        curl_easy_setopt(handle, CURLOPT_FOLLOWLOCATION, 0L) ||
        curl_easy_setopt(handle, CURLOPT_TIMEOUT_MS, 2500L) ||
        curl_easy_setopt(handle, CURLOPT_CONNECTTIMEOUT_MS, 500L) ||
        curl_easy_setopt(handle, CURLOPT_WRITEFUNCTION, Append) ||
        curl_easy_setopt(handle, CURLOPT_WRITEDATA, &body) ||
        curl_easy_perform(handle) || curl_easy_getinfo(handle, CURLINFO_RESPONSE_CODE, &status) ||
        status != 200) return {};
    return body;
}

int Run(const std::string& entrypoint) {
    umask(0077);
    const auto file = std::filesystem::path("samples-v1.json");
    const int fd = open("writer.lock", O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0 || flock(fd, LOCK_EX | LOCK_NB) < 0) return 2;
    TelemetryStore store;
    TraefikTelemetry source(entrypoint);
    // Cold start deliberately discards every previous process baseline.
    for (;;) {
        const auto start = steady_clock::now();
        auto body = Scrape();
        auto at = time_point_cast<milliseconds>(system_clock::now());
        for (const auto& sample : source.Observe(body, at, steady_clock::now())) {
            if (store.Add(sample, at) != IngestResult::Accepted) return 3;
        }
        if (!store.Save(std::filesystem::absolute(file), at)) return 4;
        std::this_thread::sleep_until(start + seconds(15));
    }
}
} // namespace

int main(int argc, char** argv) {
    if (argc != 2 || curl_global_init(CURL_GLOBAL_DEFAULT)) return 1;
    try {
        return Run(argv[1]);
    } catch (const std::exception&) {
        std::cerr << "PulseCore could not start the private Traefik collector.\n";
        return 1;
    }
}

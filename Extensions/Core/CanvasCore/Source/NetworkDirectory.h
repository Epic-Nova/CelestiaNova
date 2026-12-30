#pragma once

#include "ExtensionSpecific/NetworkCatalog.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include "Utils/PrivateDirectory.h"
#endif

namespace CanvasCore::Client {

inline std::uint64_t UpdateDirectory(const std::string& bytes, const std::string& expectedOrigin,
                                     const std::filesystem::path& path = "Configs/networks.json",
                                     std::int64_t now = Core::NetworkDirectory::Now()) {
    namespace Dir = Core::NetworkDirectory;
    namespace fs = std::filesystem;
    const auto anchor = Dir::Trust(path);
    Dir::check(expectedOrigin == anchor.origin);
    const auto envelope = Dir::Parse(bytes);
    const auto latest = Dir::Verify(envelope, anchor, now);
    auto entries = Dir::Static(path);
    Dir::Append(entries, latest.networks);

    const auto cache = fs::absolute(Dir::CachePath(path)).lexically_normal();
    const auto directory = cache.parent_path();
    fs::create_directories(directory.parent_path());
#ifdef _WIN32
    fs::create_directory(directory);
    Dir::check(fs::is_directory(fs::symlink_status(directory)));
    struct FileLock {
        HANDLE handle;
        ~FileLock() { if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle); }
    } lock{CreateFileW((directory / ".lock").c_str(), GENERIC_WRITE, 0, nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr)};
    Dir::check(lock.handle != INVALID_HANDLE_VALUE);
#else
    Core::PrivateDirectory::Require(directory, true);
    Core::PrivateDirectory::Lock lock(directory);
#endif
    // Compare while locked, including a previous list that has since expired.
    // Key changes and corrupted caches require an explicit operator reset.
    if (fs::exists(cache)) {
        const auto previous = Dir::Read(cache);
        const auto history = Dir::Verify(previous, anchor, now, true);
        if (history.revision == latest.revision) {
            Dir::check(previous == envelope);
            return history.revision;
        }
        Dir::check(latest.revision > history.revision);
    }
#ifdef _WIN32
    const auto temp = directory / "catalogue.tmp";
    Dir::check(!fs::is_symlink(fs::symlink_status(temp)));
    std::ofstream file(temp, std::ios::binary | std::ios::trunc);
    file << bytes;
    file.close();
    Dir::check(!file.fail() && MoveFileExW(temp.c_str(), cache.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH));
#else
    Core::PrivateDirectory::Write(cache, bytes);
#endif
    return latest.revision;
}

} // namespace CanvasCore::Client

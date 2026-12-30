#pragma once

#ifndef _WIN32
#include <cerrno>
#include <cstdlib>
#include <cstdio>
#include <string>
#include <filesystem>
#include <fcntl.h>
#include <stdexcept>
#include <string_view>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

namespace Core::PrivateDirectory {
namespace fs = std::filesystem;

inline fs::path Require(const fs::path& path, bool create = false) {
    if (!path.is_absolute() || path != path.lexically_normal() ||
        path.string().find_first_of("\r\n$:") != std::string::npos)
        throw std::runtime_error("An absolute private directory is required.");
    if (create && mkdir(path.c_str(), 0700) && errno != EEXIST)
        throw std::runtime_error("Cannot create private directory.");
    struct stat info{};
    if (lstat(path.c_str(), &info) || !S_ISDIR(info.st_mode) || info.st_uid != geteuid() ||
        (info.st_mode & 0777) != 0700 || fs::canonical(path) != path)
        throw std::runtime_error("An owned mode-0700 directory without symlinks is required.");
    return path;
}

inline fs::path Root(const char* variable) {
    const auto* path = std::getenv(variable);
    if (!path || !*path) throw std::runtime_error(std::string(variable) + " is required.");
    return Require(path);
}

class Descriptor {
public:
    explicit Descriptor(int fd) : fd_(fd) {
        if (fd < 0) throw std::runtime_error("Protected file unavailable.");
    }
    Descriptor(const Descriptor&) = delete;
    Descriptor& operator=(const Descriptor&) = delete;
    ~Descriptor() { close(fd_); }
    int Get() const { return fd_; }
    void Check() const {
        struct stat info{};
        if (fstat(fd_, &info) || !S_ISREG(info.st_mode) || info.st_uid != geteuid() ||
            info.st_nlink != 1 || (info.st_mode & 0077))
            throw std::runtime_error("Unsafe private file.");
    }
private:
    int fd_;
};

class Lock {
public:
    explicit Lock(const fs::path& directory)
        : file_(open((directory / ".lock").c_str(), O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0600)) {
        file_.Check();
        if (flock(file_.Get(), LOCK_EX | LOCK_NB)) throw std::runtime_error("Another operation is in progress.");
    }
private:
    Descriptor file_;
};

inline std::string Read(const fs::path& path, std::size_t limit = 1024 * 1024) {
    Descriptor file(open(path.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK));
    file.Check();
    std::string result;
    char buffer[4096];
    for (;;) {
        const auto count = read(file.Get(), buffer, sizeof(buffer));
        if (count < 0 && errno == EINTR) continue;
        if (count < 0 || result.size() + count > limit) throw std::runtime_error("Invalid protected file.");
        if (!count) return result;
        result.append(buffer, static_cast<std::size_t>(count));
    }
}

// The caller holds the directory lock for the entire read/modify/write operation.
inline void Write(const fs::path& path, std::string_view contents) {
    const auto parent = path.parent_path();
#if defined(__APPLE__)
    // Darwin has no mkostemp. Open atomically with O_CLOEXEC so a concurrent
    // spawn can never inherit a descriptor to a protected file.
    unsigned char nonce[16];
    arc4random_buf(nonce, sizeof nonce);
    constexpr char hex[] = "0123456789abcdef";
    std::string name = ".write-";
    for (auto byte : nonce) {
        name += hex[byte >> 4];
        name += hex[byte & 15];
    }
    const auto temporary = parent / name;
    Descriptor file(open(temporary.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600));
#else
    std::string temporary = (parent / ".write-XXXXXX").string();
    Descriptor file(mkostemp(temporary.data(), O_CLOEXEC));
#endif
    try {
        while (!contents.empty()) {
            const auto count = write(file.Get(), contents.data(), contents.size());
            if (count < 0 && errno == EINTR) continue;
            if (count <= 0) throw std::runtime_error("Cannot write protected file.");
            contents.remove_prefix(static_cast<std::size_t>(count));
        }
        if (fsync(file.Get()) || rename(temporary.c_str(), path.c_str()))
            throw std::runtime_error("Cannot publish protected file.");
    } catch (...) {
        unlink(temporary.c_str());
        throw;
    }
    Descriptor directory(open(parent.c_str(), O_DIRECTORY | O_RDONLY | O_CLOEXEC | O_NOFOLLOW));
    if (fsync(directory.Get())) throw std::runtime_error("Cannot synchronize private directory.");
}
} // namespace Core::PrivateDirectory
#endif

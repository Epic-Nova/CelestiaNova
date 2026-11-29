#pragma once

#include "CdnIndex.h"

#include <filesystem>
#include <memory>

namespace NovaCDN {

struct BrowseQuery {
    std::string environment;
    std::string deployment;
    std::string prefix;
    std::size_t page = 1;
    std::size_t perPage = 20;
};

class CdnMetadata {
public:
    CdnMetadata(const std::filesystem::path& directory, const std::string& pin, const CdnIndex& index);
    ~CdnMetadata();

    std::vector<const PublishedAsset*> Candidates(const BrowseQuery& query, bool publicOnly) const;

private:
    struct Database;
    std::unique_ptr<Database> database_;
    const std::string pin_;
    const CdnIndex& index_;
};

} // namespace NovaCDN

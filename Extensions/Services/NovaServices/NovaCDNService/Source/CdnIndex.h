#pragma once

#include "json.hpp"

#include <cstddef>
#include <cstdint>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

namespace NovaCDN {

enum class Visibility { Public, Protected, Private };

struct Selection {
    std::string reference;
    Visibility visibility;
    std::string version;
    std::string environment;
    std::string deployment;
};

struct PublishedAsset {
    Selection selection;
    std::string id;
    std::string sha256;
    std::uint64_t bytes;
    std::string contentType;
};

struct PublicAssetQuery {
    std::string environment;
    std::string deployment;
    std::string query;
    std::size_t page;
    std::size_t perPage;
};

Selection ParseCdnSelection(const nlohmann::json& request);
std::string_view VisibilityName(Visibility visibility);
nlohmann::json DescribeAsset(const PublishedAsset& asset);

class CdnIndex {
public:
    explicit CdnIndex(std::string_view publication);

    const PublishedAsset* Find(const Selection& selection) const;
    const PublishedAsset* FindId(const std::string& id) const;
    nlohmann::json ListPublic(const PublicAssetQuery& query) const;
    const auto& Assets() const { return assets_; }

private:
    std::unordered_map<std::string, PublishedAsset> assets_;
    std::unordered_map<std::string, std::string> selections_;
    std::vector<std::string> publicIds_;
};

} // namespace NovaCDN

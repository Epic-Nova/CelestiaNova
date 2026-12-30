#pragma once

#include <functional>
#include <string>
#include <utility>
#include <vector>

namespace CanvasCore {

// A loaded provider owns its editor, validation, authorization and commit.
// No free-form CLI strings or serialized administrative replies pass through
// the explorer. Recheck local mode after a draft has been confirmed.
enum class EditOutcome { Cancelled, Unchanged, Completed, Failed };
struct LocalEditResult {
    EditOutcome outcome;
    std::string summary;
    // Whitelisted labels and identifiers only. No raw service responses.
    std::vector<std::pair<std::string, std::string>> entries = {};
};
using LocalAccess = std::function<bool()>;
class ILocalManagementEditor {
public:
    virtual ~ILocalManagementEditor() = default;
    // A single, unnamed target opens the host's default local configuration.
    virtual std::vector<std::string> LocalEditTargets() const { return {""}; }
    virtual LocalEditResult EditLocal(const std::string& target, const LocalAccess& local) = 0;
};
}

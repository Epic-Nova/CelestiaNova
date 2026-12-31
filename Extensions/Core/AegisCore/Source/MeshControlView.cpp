#include "MeshControlProtocol.h"
#include "Core/ExtensionRegistry.h"
#include "DashboardCanvas.h"
#include <charconv>
#include <chrono>

namespace AegisDashboard {
namespace {
using Clock = std::chrono::steady_clock;

class TrafficView final {
public:
    explicit TrafficView(const Core::IAegisOperatorSession& session)
        : Session_(session), Generation_(session.OperatorSessionGeneration()) {}

    void Run(bool mouse) {
        while (Generation_ && Generation_ == Session_.OperatorSessionGeneration()) {
            Poll();
            if (!Ticket_.empty() && Clock::now() >= Expires_) Reset("Review expired. Load targets again.");
            std::string target;
            if (Selected_ < Inventory_.targets.size()) {
                const auto& item = Inventory_.targets[Selected_];
                target = Inventory_.environment + "/" + Inventory_.deployment + "  " +
                    std::to_string(Selected_ + 1) + "/" + std::to_string(Inventory_.targets.size()) + "  " +
                    item.change.service + "/" + item.change.id + "  " + item.state + "  " + item.health +
                    "  weight " + std::to_string(item.weight);
            }
            auto page = Canvas::Form("Manage network traffic", target, Status_, mouse);
            if (!Ticket_.empty()) {
                Canvas::Action(page, "cancel", "Cancel");
                Canvas::Action(page, "confirm", "Confirm change", "Single-use approval, valid for 30 seconds.");
            } else if (!Reply_.valid()) {
                Canvas::Action(page, "load", "Load targets", "Read assigned service instances from the elected Primary.");
                if (Inventory_.targets.size() > 1) {
                    Canvas::Action(page, "previous", "Previous");
                    Canvas::Action(page, "next", "Next");
                }
                if (Can("weight")) {
                    Canvas::Field(page, "weight", "Weight 1-100", Weight_);
                    Canvas::Action(page, "review-weight", "Review weight");
                }
                if (Can("offline")) Canvas::Action(page, "review-offline", "Review offline");
                if (Can("restore")) Canvas::Action(page, "review-restore", "Review restore");
            }
            Canvas::Action(page, "back", "Back");
            const auto response = Canvas::Guarded(Session_, Generation_, page, [&](const Json&) -> Json {
                if ((Reply_.valid() && Reply_.wait_for(std::chrono::seconds(0)) == std::future_status::ready) ||
                    (!Ticket_.empty() && Clock::now() >= Expires_)) return {{"exit", "update"}};
                return Json::object();
            });
            const auto id = response.value("id", "esc");
            if (id == "update") continue;
            if (id == "back" || id == "expired") return;
            if (Reply_.valid()) return;
            if (!Ticket_.empty()) {
                if (id == "confirm") Confirm();
                else { Ticket_.clear(); Status_ = "Cancelled. No change was sent."; }
            } else if (id == "load") Load();
            else if (id == "previous" || id == "next") Move(id == "previous" ? -1 : 1);
            else if (id == "review-weight") {
                Weight_ = Canvas::Value(response, "weight");
                Review("weight");
            } else if (id == "review-offline") Review("offline");
            else if (id == "review-restore") Review("restore");
            else return;
        }
    }

private:
    enum class Step { List, Review, Confirm };

    void Reset(const std::string& message) {
        Ticket_.clear();
        Inventory_ = {};
        Reply_ = {};
        Selected_ = 0;
        Status_ = message;
    }

    bool Can(const char* operation) const {
        return Selected_ < Inventory_.targets.size() && Inventory_.targets[Selected_].actions.count(operation);
    }

    void Move(int direction) {
        const auto size = Inventory_.targets.size();
        if (!size) return;
        Selected_ = (Selected_ + size + direction) % size;
        Weight_ = std::to_string(Inventory_.targets[Selected_].weight);
    }

    void Dispatch(Step step) {
        try {
            auto* mesh = dynamic_cast<Core::IMeshOperator*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("meshcore"));
            if (Reply_.valid() || !mesh || !Generation_ || Session_.OperatorSessionGeneration() != Generation_) {
                Reset("Network control is unavailable. Reconnect and load targets.");
                return;
            }
            Step_ = step;
            if (step == Step::List) Reply_ = mesh->ListMeshTargets(Generation_);
            if (step == Step::Review) {
                Expires_ = Clock::now() + std::chrono::seconds(30);
                Reply_ = mesh->ReviewMeshChange(Generation_, Change_);
            }
            if (step == Step::Confirm) Reply_ = mesh->ConfirmMeshChange(Generation_, Ticket_);
            Ticket_.clear();
            if (!Reply_.valid()) Reset("No request was queued. Load targets again.");
            else Status_ = "Waiting for the elected Primary…";
        } catch (...) {
            Reset("Request unavailable. Load targets before continuing.");
        }
    }

    void Load() {
        if (Reply_.valid() || !Ticket_.empty()) return;
        Reset("");
        Dispatch(Step::List);
    }

    void Review(const char* operation) {
        if (Reply_.valid() || !Ticket_.empty() || !Can(operation)) return;
        Change_ = Inventory_.targets[Selected_].change;
        Change_.operation = operation;
        if (Change_.operation == "weight") {
            const auto* end = Weight_.data() + Weight_.size();
            const auto parsed = std::from_chars(Weight_.data(), end, Change_.weight);
            if (parsed.ec != std::errc{} || parsed.ptr != end || Change_.weight < 1 || Change_.weight > 100) {
                Status_ = "Enter a whole number between 1 and 100.";
                return;
            }
        }
        Dispatch(Step::Review);
    }

    void Confirm() {
        if (Reply_.valid() || Ticket_.empty()) return;
        if (Clock::now() >= Expires_) Reset("Review expired. Load targets again.");
        else Dispatch(Step::Confirm);
    }

    void Poll() {
        if (!Reply_.valid() || Reply_.wait_for(std::chrono::seconds(0)) != std::future_status::ready) return;
        try {
            const auto response = Reply_.get();
            if (response.statusCode == 409) return Reset("The target or approval changed. Load targets again.");
            if (response.statusCode == 401 || response.statusCode == 403)
                return Reset("Access denied. Check your session and the network's allowed targets.");
            if (response.statusCode == 404) return Reset("Network traffic control is not enabled on this Gateway.");
            if (!response.transportSucceeded || response.statusCode != 200 || !IsJsonMediaType(response.contentType))
                return Reset("No verified receipt. Reload before retrying.");
            const auto data = ParseJson(response.body);
            if (Step_ == Step::List) {
                Inventory_ = Traffic::ReadInventory(data);
                Move(0);
                Status_ = Inventory_.targets.empty() ? "No targets are assigned." : "Select an available action to review.";
            } else if (Step_ == Step::Review) {
                Ticket_ = Traffic::Ticket(data, Inventory_, Change_);
                if (Ticket_.empty()) return Reset("Unexpected review. Load targets again.");
                Status_ = "Confirm " + Change_.operation + (Change_.operation == "weight" ?
                    " " + std::to_string(Change_.weight) : "") + " for " + Change_.service + "/" + Change_.id + "?";
            } else if (Traffic::Applied(data, Inventory_, Change_)) {
                Reset("Primary applied " + Change_.operation + " to " + Change_.service + "/" + Change_.id +
                      ". Reload to check the latest state.");
            } else Reset("Unverified result. Reload before retrying.");
        } catch (...) {
            Reset("Invalid or missing response. Reload before retrying.");
        }
    }

    const Core::IAegisOperatorSession& Session_;
    const std::uint64_t Generation_;
    std::future<Core::SecureHttpsResponse> Reply_;
    Step Step_ = Step::List;
    std::size_t Selected_ = 0;
    Traffic::Inventory Inventory_;
    Core::MeshChange Change_;
    Clock::time_point Expires_{};
    std::string Weight_, Ticket_, Status_;
};
} // namespace

void RunMeshControls(const Core::IAegisOperatorSession& session, bool mouse) {
    TrafficView(session).Run(mouse);
}

} // namespace AegisDashboard

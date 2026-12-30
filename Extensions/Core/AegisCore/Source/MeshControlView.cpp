#include "MeshControlProtocol.h"
#include "Core/ExtensionRegistry.h"
#include "Utils/ConsoleStyle.h"
#include <ftxui/component/component.hpp>
#include <ftxui/dom/elements.hpp>
#include <charconv>
#include <chrono>

namespace AegisDashboard {
namespace {
using namespace ftxui;
using Clock = std::chrono::steady_clock;

class TrafficView final : public ComponentBase {
public:
    explicit TrafficView(const Core::IAegisOperatorSession& session) : Session_(session) {
        const auto idle = [this] { return !Reply_.valid() && Ticket_.empty(); };
        const auto browse = [this] { return Inventory_.targets.size() > 1; };
        Add(Container::Vertical({
            Maybe(Container::Vertical({
                Container::Horizontal({
                    Button("Load targets", [this] { Load(); }, Utils::ConsoleStyle::Action()),
                    Maybe(Button("Previous", [this] { Move(-1); }, Utils::ConsoleStyle::Action()), browse),
                    Maybe(Button("Next", [this] { Move(1); }, Utils::ConsoleStyle::Action()), browse),
                }),
                Maybe(Container::Horizontal({
                    Input(&Weight_, "Weight 1-100"),
                    Button("Review weight", [this] { Review("weight"); }, Utils::ConsoleStyle::Action()),
                }), [this] { return Can("weight"); }),
                Maybe(Button("Review offline", [this] { Review("offline"); }, Utils::ConsoleStyle::Action(true)), [this] { return Can("offline"); }),
                Maybe(Button("Review restore", [this] { Review("restore"); }, Utils::ConsoleStyle::Action()), [this] { return Can("restore"); }),
            }), idle),
            Maybe(Container::Horizontal({
                Button("Cancel", [this] { Ticket_.clear(); Status_ = "Cancelled. No change was sent."; }, Utils::ConsoleStyle::Action()),
                Button("Confirm change", [this] { Confirm(); }, Utils::ConsoleStyle::Action(true)),
            }), [this] { return !Ticket_.empty(); }),
        }));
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

    Element OnRender() override {
        const auto generation = Session_.OperatorSessionGeneration();
        if (!generation || generation != Generation_) {
            Reset("Read assigned service instances from the elected Primary.");
            Generation_ = generation;
        }
        if (!generation) return text("Network administrator sign-in required.");
        Poll();
        if (!Ticket_.empty() && Clock::now() >= Expires_) Reset("Review expired. Load targets again.");
        Elements rows;
        if (Selected_ < Inventory_.targets.size()) {
            const auto& item = Inventory_.targets[Selected_];
            rows.push_back(paragraph(Inventory_.environment + "/" + Inventory_.deployment + "  " +
                std::to_string(Selected_ + 1) + "/" + std::to_string(Inventory_.targets.size()) + "  " +
                item.change.service + "/" + item.change.id + "  " + item.state + "  " + item.health +
                "  weight " + std::to_string(item.weight)) | ftxui::bold);
        }
        rows.push_back(paragraph(Status_) | color(Ticket_.empty() ? Utils::ConsoleStyle::Accent : Utils::ConsoleStyle::Notice));
        rows.push_back(ChildAt(0)->Render());
        return vbox(std::move(rows));
    }

    const Core::IAegisOperatorSession& Session_;
    std::uint64_t Generation_ = 0;
    std::future<Core::SecureHttpsResponse> Reply_;
    Step Step_ = Step::List;
    std::size_t Selected_ = 0;
    Traffic::Inventory Inventory_;
    Core::MeshChange Change_;
    Clock::time_point Expires_{};
    std::string Weight_, Ticket_, Status_;
};
} // namespace

ftxui::Component BuildMeshControls(const Core::IAegisOperatorSession& session) {
    return ftxui::Make<TrafficView>(session);
}

} // namespace AegisDashboard

#include "InfrastructureDashboard.h"
#include "InfrastructureTopology.h"
#include "Core/ExtensionRegistry.h"
#include "ExtensionSpecific/IMeshOperator.h"
#include "ExtensionSpecific/INetworkClientSession.h"
#include "../../Agents/HTTPAgent/Source/IHTTPAgent.h"

#include "DashboardCanvas.h"
#include <openssl/crypto.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <future>
#include <memory>
#include <thread>

namespace AegisDashboard {
namespace {
using namespace Infrastructure;
using Clock = std::chrono::steady_clock;

// Paginate long fingerprints and reviews at UTF-8 boundaries. The confirm
// action is unavailable until the operator reaches the last review page.
std::vector<std::string> Parts(std::string_view text, std::size_t width) {
    std::vector<std::string> out;
    while (!text.empty()) {
        auto n = std::min(width, text.size());
        while (n && n < text.size() && (static_cast<unsigned char>(text[n]) & 0xC0) == 0x80) --n;
        if (!n) throw std::invalid_argument("Invalid review text.");
        out.emplace_back(text.substr(0, n));
        text.remove_prefix(n);
    }
    return out;
}

struct Entry {
    std::string label, contents;
    int selected = 0;
    std::vector<std::string> options;
};

struct Upload {
    std::atomic<bool> stop{false};
    std::atomic<unsigned> percent{0};
    std::atomic<bool> throttled{false};
};

std::future<Core::SecureHttpsResponse> Send(const Core::IAegisOperatorSession& session,
    std::uint64_t generation, const std::string& origin, const Json& data) {
    auto* http = dynamic_cast<Core::IHTTPAgent*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("httpagent"));
    if (!http || !generation || origin.empty()) return {};
    Core::SecureHttpsRequest request;
    request.url = origin + Core::MeshControlPath;
    request.method = "POST";
    request.headers = {{"Accept", "application/json"}, {"Content-Type", "application/json"}};
    request.body = data.dump();
    request.timeoutMs = 8000;
    std::uint64_t current = 0;
    if (!session.AuthorizeOperatorRequest(origin, request, current) || current != generation) return {};
    return http->DispatchSecureHttpsFuture(request);
}

// A 16 MiB upload needs more than a thousand sequential acknowledgements.
// Do not pace file transfers by the terminal redraw timer. The worker never
// confirms a change and rechecks the signed-in generation for every chunk.
Core::SecureHttpsResponse Transfer(std::shared_ptr<Upload> progress, const Core::IAegisOperatorSession& session,
                                  std::uint64_t generation, const std::string& origin, const std::string& path,
                                  Json request) {
    Archive file;
    try {
        file = Archive::Read(path);
    } catch (...) {
        throw std::invalid_argument("Select a regular .zip or .html file up to 16 MiB using its absolute path.");
    }
    const auto id = request.at("id").get<std::string>();
    using namespace std::chrono_literals;
    Clock::time_point next{};
    unsigned retryBudget = 6;
    auto post = [&](const Json& body) -> Core::SecureHttpsResponse {
        // HTTPAgent owns the promise. Keep both rate-limit waits and in-flight
        // requests interruptible when the operator cancels or closes the view.
        while (!progress->stop && Clock::now() < next)
            std::this_thread::sleep_until(std::min(next, Clock::now() + 20ms));
        if (progress->stop) return {};
        progress->throttled = false;
        auto future = Send(session, generation, origin, body);
        if (!future.valid()) return {};
        next = Clock::now() + 110ms;
        while (!progress->stop)
            if (future.wait_for(20ms) == std::future_status::ready) return future.get();
        return {};
    };
    while (file.offset < file.data.size()) {
        const auto block = file.Chunk(id);
        auto reply = post(block);
        for (unsigned retries = 0; retryBudget && !progress->stop; ++retries) {
            const unsigned delay = UploadBackoffSeconds(reply, retries);
            if (!delay) break;
            --retryBudget;
            progress->throttled = true;
            next = Clock::now() + std::chrono::seconds(delay);
            reply = post(block);
        }
        if (!reply.transportSucceeded || reply.statusCode != 200) return reply;
        if (!IsJsonMediaType(reply.contentType)) return {};
        file.Advance(ParseJson(reply.body));
        progress->percent = static_cast<unsigned>(100 * file.offset / file.data.size());
    }
    request["inputs"]["artifact"] = file.digest;
    return post(request); // Review requests are never retried.
}

class InfrastructureView final {
public:
    explicit InfrastructureView(const Core::IAegisOperatorSession& session)
        : Session_(session), Generation_(session.OperatorSessionGeneration()) {
        if (const auto* client = dynamic_cast<const Core::INetworkClientSession*>(&session))
            Origin_ = client->GatewayOrigin();
    }

    ~InfrastructureView() {
        if (Upload_) Upload_->stop = true;
        WipeFields();
    }

    bool BrowseResources(bool mouse) {
        Reload();
        while (Generation_ && Session_.OperatorSessionGeneration() == Generation_) {
            Poll();
            if (Page_ == Approval && Clock::now() >= Expires_) Clear("Approval expired. Refresh the network.");
            auto page = Describe(mouse);
            auto response = Canvas::Guarded(Session_, Generation_, page, [&](const Json&) -> Json {
                if (Reply_.valid() && Reply_.wait_for(std::chrono::seconds(0)) == std::future_status::ready)
                    return {{"exit", "update"}};
                if (Page_ == Approval) {
                    if (Clock::now() >= Expires_) return {{"exit", "update"}};
                    return {{"subtitle", ReviewStatus()}};
                }
                if (Upload_) return {{"notice", UploadStatus()}, {"percent", Upload_->percent.load()}};
                return Json::object();
            });
            const auto id = response.value("id", "esc");
            if (id == "expired" || id == "quit") return false;
            if (id == "update") continue;
            if (Page_ == EditForm || Page_ == Approval) {
                if (id == "esc" || id == "cancel") Cancel();
                else if (Page_ == Approval) {
                    if (id == "previous" && ReviewPage_) --ReviewPage_;
                    else if (id == "next" && ReviewPage_ + 1 < ReviewPages_.size()) ++ReviewPage_;
                    else if (id == "confirm") Confirm();
                } else if (id == "submit") {
                    for (std::size_t i = 0; i < Inputs_.size(); ++i) {
                        auto& input = Inputs_[i];
                        const auto key = Canvas::FieldId(i);
                        if (!input.options.empty()) {
                            input.selected = Canvas::Choice(response, key, input.options, input.selected);
                        } else {
                            input.contents = Canvas::Value(response, key, input.contents);
                            if (Current()->actions.at(Command_).fields.at(i).type == "secret" &&
                                response.contains("values") && response.at("values").contains(key)) {
                                auto& value = response.at("values").at(key).get_ref<std::string&>();
                                OPENSSL_cleanse(value.data(), value.size());
                            }
                        }
                    }
                    Submit();
                }
                continue;
            }
            if (Page_ == Busy) {
                if (id == "esc" || id == "back") return false;
                if (id == "stop" && Upload_) Upload_->stop = true;
                continue;
            }
            if (id == "f6" || id == "catalog") return true;
            if (id == "refresh") { Reload(); continue; }
            if (MapOpen_) {
                MapList_ = response.value("list", false);
                const auto selected = response.value("selected", "");
                if (Index_.targets.count(selected)) MapSelection_ = selected;
                if (id == "open" && Index_.targets.count(selected)) OpenSelection(selected);
                else { MapOpen_ = false; Filter(); }
                continue;
            }
            if (id == "esc" || id == "back") return false;
            if ((id == "f2" || id == "map") && !Index_.targets.empty()) { MapOpen_ = true; continue; }
            Focus_ = id;
            if (id == "all") { Server_.clear(); Filters_ = {-1, -1}; }
            if (id == "section") Section_ = Canvas::Choice(response, id, Sections_, Section_);
            if (id == "network") Network_ = Canvas::Choice(response, id, Networks_, Network_);
            if (id == "resource") Selected_ = Canvas::Choice(response, id, Names_, Selected_);
            if (id == "attribute") Property_ = Canvas::Choice(response, id, Properties_, Property_);
            if (id == "open") {
                Command_ = Canvas::Choice(response, "action", Commands_, Command_);
                Edit();
            }
        }
        return false;
    }

private:
    enum Page { Browse, EditForm, Approval, Busy };
    enum class Request { View, Review, Confirm, Download };

    void OpenSelection(const std::string& key) {
        const auto selected = Index_.targets.find(key);
        if (selected == Index_.targets.end()) return;
        const auto& target = selected->second;
        MapOpen_ = false;
        Section_ = 0;
        Network_ = target.network;
        Server_ = target.resource.empty() ? target.server : std::string{};
        Filters_ = {-1, -1};
        Filter();
        Focus_ = "resource";
        if (!target.resource.empty()) {
            const auto match = std::find_if(Matches_.begin(), Matches_.end(), [&](std::size_t n) {
                return Inventory_.resources[n].id == target.resource;
            });
            if (match == Matches_.end()) return;
            Selected_ = static_cast<int>(match - Matches_.begin());
            Filter();
            if (!Commands_.empty()) Focus_ = "action";
        }
    }

    const Resource* Current() const {
        if (static_cast<std::size_t>(Selected_) >= Matches_.size()) return nullptr;
        return &Inventory_.resources.at(Matches_[Selected_]);
    }

    void WipeFields() {
        for (auto& field : Inputs_) OPENSSL_cleanse(field.contents.data(), field.contents.size());
        Inputs_.clear();
    }

    void Cancel() {
        WipeFields();
        Review_ = {};
        ReviewPages_.clear();
        Page_ = Browse;
        Notice_ = "Cancelled. No changes were confirmed.";
    }

    void Clear(std::string notice) {
        Cancel();
        MapOpen_ = false;
        MapWarning_.clear();
        Map_ = {};
        Focus_.clear();
        MapSelection_.clear();
        Index_ = {};
        Server_.clear();
        Inventory_ = {};
        Section_ = Network_ = Selected_ = Property_ = Command_ = 0;
        Sections_ = {"All sections"};
        Networks_ = {"All networks"};
        NetworkIds_ = {""};
        Scope_.clear();
        Commands_.clear();
        Properties_.clear();
        Matches_.clear();
        Names_.clear();
        Displayed_.clear();
        Notice_ = std::move(notice);
    }

    void Reload() {
        Clear({});
        Dispatch(Request::View, {{"action", "dashboard"}, {"op", "view"}});
    }

    void Filter() {
        if (Filters_ != std::make_pair(Section_, Network_)) {
            if (Filters_.second >= 0 && Filters_.second != Network_) Server_.clear();
            Filters_ = {Section_, Network_};
            Names_.clear();
            Matches_.clear();
            Selected_ = 0;
            Displayed_.clear();
            Commands_.clear();
            for (std::size_t i = 0; i < Inventory_.resources.size(); ++i) {
                const auto& row = Inventory_.resources[i];
                if (Section_ && row.section != Inventory_.sections.at(Section_ - 1).id) continue;
                if (Network_ && row.network != NetworkIds_.at(Network_)) continue;
                if (!Server_.empty() && Index_.targets.at(row.id).server != Server_) continue;
                Matches_.push_back(i);
                Names_.push_back(row.name);
            }
            Canvas::Unique(Names_);
        }
        const auto* row = Current();
        if (row && row->id != Displayed_) {
            Displayed_ = row->id;
            Property_ = Command_ = 0;
            Properties_.clear();
            for (const auto& pair : row->attributes)
                for (const auto& part : Parts(pair.first + "  " + pair.second, 50)) Properties_.push_back(part);
            Canvas::Unique(Properties_);
            Commands_.clear();
            for (const auto& cmd : row->actions) Commands_.push_back((cmd.danger ? "! " : "") + cmd.label);
            Canvas::Unique(Commands_);
        }
    }

    void Edit() {
        const auto* row = Current();
        if (!row || Filters_ != std::make_pair(Section_, Network_) || row->id != Displayed_ || static_cast<std::size_t>(Command_) >= row->actions.size()) return;
        const auto& cmd = row->actions[Command_];
        Heading_ = row->network + " / " + row->name + "  ·  " + cmd.label;
        Danger_ = cmd.danger;
        SubmitLabel_ = cmd.download ? "Download" : "Review request";
        WipeFields();
        Inputs_.resize(cmd.fields.size());
        for (std::size_t i = 0; i < Inputs_.size(); ++i) {
            const auto& field = cmd.fields[i];
            auto& input = Inputs_[i];
            auto label = field.label + (field.required ? " *" : "");
            if (field.min) label += "   min " + std::to_string(*field.min);
            if (field.max) label += "   max " + std::to_string(*field.max);
            if (field.type == "archive") {
                label += "   Absolute ZIP or HTML path (up to 16 MiB) or staged SHA-256";
                SubmitLabel_ = "Stage and review";
            }
            input.label = std::move(label);
            if (field.type == "select") {
                input.options = field.options;
                input.options.insert(input.options.begin(), "Select a value");
                Canvas::Unique(input.options);
                for (std::size_t j = 0; j < field.options.size(); ++j)
                    if (field.options[j] == field.value) input.selected = static_cast<int>(j + 1);
            } else input.contents = field.value;
        }
        Page_ = EditForm;
        Notice_ = cmd.download ? "Save a new file under CelestiaDownloads in your home directory." :
                  "Review the proposed change before confirming.";
    }

    void Submit() {
        if (Page_ != EditForm || !Current()) return;
        const auto& row = *Current();
        const auto& action = row.actions.at(Command_);
        std::vector<std::string> values;
        std::string path;
        for (std::size_t i = 0; i < Inputs_.size(); ++i) {
            const auto& input = Inputs_[i];
            const auto& field = action.fields[i];
            values.push_back(input.selected ? field.options.at(input.selected - 1) : input.contents);
            if (field.type == "archive" && !values.back().empty() && !IsDigest(values.back())) {
                // Validate the rest of the form without ever sending a local path.
                path = values.back();
                values.back() = std::string(64, '0');
            }
        }
        try {
            auto request = Submission(row, action, values);
            WipeFields();
            Dispatch(action.download ? Request::Download : Request::Review, std::move(request), path);
        } catch (const std::invalid_argument& error) {
            Notice_ = error.what();
        } catch (...) {
            Notice_ = "Invalid inputs. Check the displayed fields.";
        }
        for (auto& value : values) OPENSSL_cleanse(value.data(), value.size());
        if (Page_ == EditForm && Current()) {
            for (std::size_t i = 0; i < Inputs_.size(); ++i) {
                if (Current()->actions.at(Command_).fields.at(i).type != "secret") continue;
                auto& input = Inputs_[i].contents;
                OPENSSL_cleanse(input.data(), input.size());
                input.clear();
            }
        }
    }

    void Confirm() {
        if (Page_ != Approval || Review_.ticket.empty() || ReviewPage_ + 1 != ReviewPages_.size()) return;
        if (Clock::now() >= Expires_) return Clear("Approval expired. Refresh the network.");
        Json confirm{{"action", "dashboard"}, {"op", "confirm"}, {"ticket", Review_.ticket}};
        Review_ = {};
        Dispatch(Request::Confirm, std::move(confirm));
    }

    void Dispatch(Request operation, Json body, const std::string& path = {}) {
        if (Reply_.valid()) return;
        Page_ = Busy;
        Pending_ = operation;
        Notice_ = "Waiting for the Primary…";
        try {
            if (path.empty()) Reply_ = Send(Session_, Generation_, Origin_, body);
            else {
                Upload_ = std::make_shared<Upload>();
                Reply_ = std::async(std::launch::async, Transfer, Upload_, std::cref(Session_),
                                    Generation_, Origin_, path, std::move(body));
            }
            if (!Reply_.valid()) Clear("No request was queued. Refresh or reconnect.");
        } catch (...) {
            Clear("Request unavailable. Refresh before continuing.");
        }
    }

    void Poll() {
        if (!Reply_.valid() || Reply_.wait_for(std::chrono::seconds(0)) != std::future_status::ready) return;
        const bool uploading = Upload_ != nullptr;
        const auto aborted = uploading && Upload_->stop.load();
        Upload_.reset();
        try {
            auto response = Reply_.get();
            if (aborted) return Clear("Upload cancelled. No deployment was confirmed.");
            if (uploading && response.statusCode == 401)
                return Clear("Session expired or invalid. Sign in again and check the staged website. No release was confirmed.");
            if (!response.transportSucceeded || response.statusCode != 200)
                return Clear(Error(response.statusCode));
            if (!IsJsonMediaType(response.contentType)) return Clear("Unrecognized response. Refresh the network.");
            auto data = ParseJson(response.body);
            OPENSSL_cleanse(response.body.data(), response.body.size());
            if (Pending_ == Request::View) {
                if (data.contains("environment") && data.contains("deployment") && data.contains("term")) {
                    const auto scope = SafeText(data.at("environment").get<std::string>() + "/" +
                        data.at("deployment").get<std::string>(), 128) + "   term " +
                        std::to_string(data.at("term").get<std::uint64_t>());
                    if (Inventory_.cursor && scope != Scope_) return Clear(Error(409));
                    Scope_ = scope;
                }
                Inventory_.Append(data);
                if (Inventory_.cursor) {
                    Dispatch(Request::View, {{"action", "dashboard"}, {"op", "view"}, {"cursor", Inventory_.cursor}});
                    return;
                }
                // Empty menus stay discoverable. Only resource rows carry commands.
                for (const auto& menu : Inventory_.sections) Sections_.push_back(menu.label);
                for (const auto& [id, label] : Inventory_.networks) {
                    NetworkIds_.push_back(id);
                    Networks_.push_back(label);
                }
                Filters_ = {-1, -1};
                Page_ = Browse;
                Notice_ = Inventory_.resources.empty() ? "No assigned resources." : "Select a resource. Tab moves to its actions.";
                const auto warnings = data.value("warnings", Json::array());
                for (const auto& warning : warnings)
                    Notice_ += "  " + SafeText(warning.get<std::string>(), 240);
                if (!warnings.empty() || Inventory_.resources.empty()) MapWarning_ = Notice_;
                Canvas::Unique(Sections_);
                Canvas::Unique(Networks_);
                Map_ = Index_.Build(Inventory_, Scope_);
                MapOpen_ = !Index_.targets.empty();
            } else if (Pending_ == Request::Review) {
                Review_ = ReadReview(data);
                Expires_ = Clock::now() + std::chrono::seconds(30);
                Page_ = Approval;
                ReviewPage_ = 0;
                ReviewPages_ = Parts(Review_.preview, 96);
            } else if (Pending_ == Request::Download) {
                try {
                    const auto name = SaveArtifact(data);
                    Clear("Saved CelestiaDownloads/" + name + " in your home directory.");
                } catch (...) {
                    Clear("Could not save safely. Check the file format, folder permissions and existing files.");
                }
            } else Clear(Message(data) + " Refresh to check the latest state.");
        } catch (const std::invalid_argument&) {
            Clear("Invalid response or local file. Check the network and input format.");
        } catch (...) {
            Clear("No verified receipt. Reload before retrying.");
        }
    }

    std::string ReviewStatus() const {
        return "Review " + std::to_string(ReviewPage_ + 1) + "/" + std::to_string(ReviewPages_.size()) +
               "   Expires in " + std::to_string(std::chrono::ceil<std::chrono::seconds>(
                    Expires_ - Clock::now()).count()) + " seconds";
    }

    std::string UploadStatus() const {
        if (Upload_->throttled) return "Gateway busy. Waiting to retry this block…";
        return "Uploading website   " + std::to_string(Upload_->percent.load()) + "%";
    }

    Json Describe(bool mouse) {
        if (MapOpen_) {
            auto page = Core::CanvasGraph(Map_);
            page["keys"] = {"f2", "f6"};
            page["mesh"] = true;
            page["mouse"] = mouse;
            page["selected"] = MapSelection_;
            page["notice"] = MapWarning_;
            page["list"] = MapList_;
            return page;
        }
        auto page = Canvas::Form("Infrastructure", Scope_, Notice_, mouse);
        if (Page_ == Busy) {
            if (Upload_) {
                page["notice"] = UploadStatus();
                page["percent"] = Upload_->percent.load();
                Canvas::Action(page, "stop", "Cancel upload");
            }
            Canvas::Action(page, "back", "Back");
        } else if (Page_ == Approval) {
            page["title"] = Heading_;
            page["subtitle"] = ReviewStatus();
            page["notice"] = ReviewPages_.at(ReviewPage_);
            Canvas::Action(page, "cancel", "Cancel");
            if (ReviewPage_) Canvas::Action(page, "previous", "Previous");
            if (ReviewPage_ + 1 < ReviewPages_.size()) Canvas::Action(page, "next", "Read more");
            else Canvas::Action(page, "confirm", "Confirm change", Danger_ ? "Potentially disruptive change." : "");
        } else if (Page_ == EditForm) {
            page["title"] = Heading_;
            const auto& action = Current()->actions.at(Command_);
            for (std::size_t i = 0; i < Inputs_.size(); ++i) {
                const auto& input = Inputs_[i];
                const auto& type = action.fields.at(i).type;
                const auto key = Canvas::FieldId(i);
                if (type == "select") Canvas::Select(page, key, input.label, input.options, input.selected);
                else {
                    auto& field = Canvas::Field(page, key, input.label, input.contents);
                    field["secret"] = type == "secret";
                    field["multiline"] = type == "textarea";
                }
            }
            Canvas::Action(page, "cancel", "Back");
            Canvas::Action(page, "submit", SubmitLabel_);
        } else {
            Filter();
            page["keys"] = {"f2", "f6"};
            page["help"] = "F2  Topology    F6  Auth & CDN    Left / right  Choose an option";
            Canvas::Action(page, "refresh", "Refresh network", Scope_);
            if (!Server_.empty()) Canvas::Action(page, "all", "All servers", Index_.servers.at(Server_));
            if (Sections_.size() > 1) Canvas::Select(page, "section", "Section", Sections_, Section_, true);
            if (Networks_.size() > 1) Canvas::Select(page, "network", "Network", Networks_, Network_, true);
            if (Section_ > 0) {
                const auto& menu = Inventory_.sections.at(Section_ - 1);
                if (Matches_.empty()) {
                    auto message = menu.empty.empty() ? "No matching resources in this selection." : menu.empty;
                    page["notice"] = (menu.state == "unavailable" ? "Unavailable. " : "") + message;
                } else if (!menu.description.empty()) page["notice"] = menu.description;
            } else if (Matches_.empty() && !Inventory_.resources.empty()) {
                page["notice"] = "No matching resources. Change the section or network.";
            }
            if (const auto* row = Current()) {
                Canvas::Select(page, "resource", "Resource", Names_, Selected_, true);
                page["items"].back()["description"] = row->id + "   " + row->network + " / " + row->kind +
                    "   " + row->status + "   " + row->detail;
                if (!Commands_.empty()) {
                    Canvas::Select(page, "action", "Action", Commands_, Command_);
                    Canvas::Action(page, "open", "Open action");
                }
                if (!Properties_.empty()) {
                    Canvas::Select(page, "attribute", "Properties", Properties_, Property_, true);
                    page["items"].back()["description"] = Properties_.at(Property_);
                }
            }
            if (!Index_.targets.empty()) Canvas::Action(page, "map", "Network topology", "F2   Show topology.");
            Canvas::Action(page, "catalog", "Auth & CDN", "F6   Inspect published Gateway operations.");
            Canvas::Action(page, "back", "Back");
            const auto& items = page.at("items");
            for (std::size_t i = 0; i < items.size(); ++i)
                if (items.at(i).at("id") == Focus_) page["index"] = i;
        }
        return page;
    }

    const Core::IAegisOperatorSession& Session_;
    const std::uint64_t Generation_;
    std::string Origin_, Scope_, Notice_, Displayed_, Heading_, SubmitLabel_;
    bool Danger_ = false;
    int Page_ = Browse;
    int Section_ = 0, Network_ = 0, Selected_ = 0, Property_ = 0, Command_ = 0;
    std::pair<int, int> Filters_{-1, -1};
    std::vector<std::string> Sections_, Networks_, NetworkIds_, Names_, Properties_, Commands_;
    std::vector<std::size_t> Matches_;
    std::vector<std::string> ReviewPages_;
    std::size_t ReviewPage_ = 0;
    std::string Focus_, MapSelection_;
    std::vector<Entry> Inputs_;
    Inventory Inventory_;
    TopologyIndex Index_;
    Utils::Topology::Model Map_;
    bool MapOpen_ = false, MapList_ = false;
    std::string Server_, MapWarning_;
    Review Review_;
    Clock::time_point Expires_{};
    Request Pending_ = Request::View;
    std::shared_ptr<Upload> Upload_;
    std::future<Core::SecureHttpsResponse> Reply_;
};
} // namespace

bool BrowseInfrastructure(const Core::IAegisOperatorSession& session, bool mouse) {
    return InfrastructureView(session).BrowseResources(mouse);
}

} // namespace AegisDashboard

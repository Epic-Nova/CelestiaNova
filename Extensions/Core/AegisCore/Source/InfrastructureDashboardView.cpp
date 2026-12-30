#include "InfrastructureDashboard.h"
#include "InfrastructureTopology.h"
#include "Core/ExtensionRegistry.h"
#include "ExtensionSpecific/IMeshOperator.h"
#include "ExtensionSpecific/INetworkClientSession.h"
#include "../../Agents/HTTPAgent/Source/IHTTPAgent.h"

#include "Utils/ConsoleStyle.h"
#include "Utils/TopologyView.h"
#include <ftxui/component/component.hpp>
#include <ftxui/component/event.hpp>
#include <ftxui/dom/elements.hpp>
#include <ftxui/screen/string.hpp>
#include <ftxui/screen/terminal.hpp>
#include <openssl/crypto.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <future>
#include <memory>
#include <thread>

namespace AegisDashboard {
namespace {
using namespace ftxui;
using namespace Infrastructure;
using Clock = std::chrono::steady_clock;

// Keep long DNS values and fingerprints readable even when they have no
// spaces. The right-hand list scrolls through every continuation line.
void Wrap(std::vector<std::string>& lines, std::string_view value, int width) {
    std::string part;
    int cells = 0;
    for (const auto& glyph : Utf8ToGlyphs(value)) {
        if (cells >= width && !glyph.empty()) {
            lines.push_back(std::move(part));
            part = "  ";
            cells = 2;
        }
        part += glyph;
        ++cells;
    }
    if (!part.empty()) lines.push_back(std::move(part));
}

struct Entry {
    std::string contents;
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

class InfrastructureView final : public ComponentBase {
public:
    explicit InfrastructureView(const Core::IAegisOperatorSession& session)
        : Session_(session), Generation_(session.OperatorSessionGeneration()) {
        if (const auto* client = dynamic_cast<const Core::INetworkClientSession*>(&session))
            Origin_ = client->GatewayOrigin();
        auto filters = Container::Horizontal({
            Button("Refresh network", [this] { Reload(); }, Utils::ConsoleStyle::Action()),
            Maybe(Button("All servers", [this] { Server_.clear(); Filters_ = {-1, -1}; },
                         Utils::ConsoleStyle::Action()), [this] { return !Server_.empty(); }),
            Maybe(Dropdown(&Sections_, &Section_), [this] { return Sections_.size() > 1; }),
            Maybe(Dropdown(&Networks_, &Network_), [this] { return Networks_.size() > 1; }),
        });
        auto jump = MenuOption::Vertical();
        jump.on_enter = [this] { if (!Commands_.empty()) ActionPicker_->TakeFocus(); };
        ResourceList_ = Menu(&Names_, &Selected_, jump);
        auto details = Menu(&Properties_, &Property_, jump);
        auto columns = Container::Horizontal({ResourceList_, details});
        auto panel = Renderer(columns, [this, details] {
            auto* row = Current();
            if (!row) return paragraph("No resources match this selection.");
            return hbox({
                ResourceList_->Render() | vscroll_indicator | yframe | size(WIDTH, LESS_THAN, 35) | flex,
                separatorLight(),
                vbox({hbox({text(row->name) | ftxui::bold, filler(), text(" " + row->status) |
                                color(row->status == "healthy" ? Utils::ConsoleStyle::Success : Utils::ConsoleStyle::Notice)}),
                      text(row->network + " / " + row->kind) | color(Utils::ConsoleStyle::Accent),
                      paragraph(row->detail), details->Render() | vscroll_indicator | yframe | flex}) | flex
            }) | size(HEIGHT, LESS_THAN, 10);
        });
        ActionPicker_ = Dropdown(&Commands_, &Command_);
        auto choose = Container::Horizontal({
            ActionPicker_,
            Button("Open action", [this] { Edit(); }, Utils::ConsoleStyle::Action())
        });
        auto browse = Container::Vertical({filters, Maybe(panel, [this] { return Current() != nullptr; }),
                                       Maybe(choose, [this] { return !Commands_.empty(); })});
        FormButtons_ = Container::Horizontal({
            Button("Back", [this] { Cancel(); }, Utils::ConsoleStyle::Action()),
            Button(&SubmitLabel_, [this] { Submit(); }, Utils::ConsoleStyle::Action())
        });
        auto form = Container::Vertical({Maybe(Fields_, [this] { return !Inputs_.empty(); }), FormButtons_});
        CancelReview_ = Button("Cancel", [this] { Cancel(); }, Utils::ConsoleStyle::Action());
        auto confirm = Container::Horizontal({
            CancelReview_,
            Maybe(Button("Previous", [this] { if (ReviewPage_) --ReviewPage_; }, Utils::ConsoleStyle::Action()),
                  [this] { return ReviewPage_ > 0; }),
            Maybe(Button("Read more", [this] { if (ReviewPage_ + 1 < ReviewPages_.size()) ++ReviewPage_; }, Utils::ConsoleStyle::Action()),
                  [this] { return ReviewPage_ + 1 < ReviewPages_.size(); }),
            Maybe(Button("Confirm change", [this] { Confirm(); }, Utils::ConsoleStyle::Action(true)),
                  [this] { return ReviewPage_ + 1 == ReviewPages_.size(); }),
        });
        auto busy = Maybe(Button("Cancel upload", [this] { if (Upload_) Upload_->stop = true; }, Utils::ConsoleStyle::Action()),
                          [this] { return Upload_ != nullptr; });
        Add(Container::Tab({browse, form, confirm, busy}, &Page_));
    }

    ~InfrastructureView() override {
        if (Upload_) Upload_->stop = true;
        WipeFields();
    }

private:
    enum Page { Browse, EditForm, Approval, Busy };
    enum class Request { View, Review, Confirm, Download };

    void OpenSelection() {
        const auto selected = Index_.targets.find(Map_.SelectedId());
        if (selected == Index_.targets.end()) return;
        const auto& target = selected->second;
        if (Map_.Inspecting()) Map_.Handle(Event::Escape);
        MapOpen_ = false;
        Section_ = 0;
        Network_ = target.network;
        Server_ = target.resource.empty() ? target.server : std::string{};
        Filters_ = {-1, -1};
        Filter();
        if (!target.resource.empty()) {
            const auto match = std::find_if(Matches_.begin(), Matches_.end(), [&](std::size_t n) {
                return Inventory_.resources[n].id == target.resource;
            });
            if (match == Matches_.end()) return;
            Selected_ = static_cast<int>(match - Matches_.begin());
            Filter();
            if (!Commands_.empty()) {
                ActionPicker_->TakeFocus();
                return;
            }
        }
        if (Current()) ResourceList_->TakeFocus();
    }

    bool OnEvent(Event event) override {
        if (Page_ == Browse && event == Event::F2 && !Index_.targets.empty()) {
            MapOpen_ = !MapOpen_;
            // FTXUI can deliver a navigation key before the next repaint.
            if (!MapOpen_) Filter();
            TakeFocus();
            return true;
        }
        if (MapOpen_) {
            if (event == Event::F6 || (event.is_mouse() && !MapBounds_.Contain(event.mouse().x, event.mouse().y)))
                return false;
            using Result = Utils::Topology::Result;
            switch (Map_.Handle(event)) {
                case Result::Ignored: return false;
                case Result::Handled: if (event.is_mouse()) TakeFocus(); break;
                case Result::Controls:
                case Result::Close: MapOpen_ = false; Filter(); TakeFocus(); break;
                case Result::Open: OpenSelection(); break;
                case Result::Refresh: Reload(); break;
            }
            return true;
        }
        if (event == Event::Escape && (Page_ == EditForm || Page_ == Approval)) {
            Cancel();
            return true;
        }
        // Labels occupy the even entries. Leave the field group at either
        // boundary instead of cycling between inputs indefinitely.
        if (Page_ == EditForm && !Inputs_.empty() && (event == Event::Tab || event == Event::TabReverse)) {
            auto first = Fields_->ChildAt(1);
            auto last = Fields_->ChildAt(Fields_->ChildCount() - 1);
            auto back = FormButtons_->ChildAt(0);
            auto submit = FormButtons_->ChildAt(1);
            if (event == Event::Tab) {
                if (last->Focused()) { back->TakeFocus(); return true; }
                if (submit->Focused()) { first->TakeFocus(); return true; }
            } else {
                if (first->Focused()) { submit->TakeFocus(); return true; }
                if (back->Focused()) { last->TakeFocus(); return true; }
            }
        }
        return ComponentBase::OnEvent(event);
    }

    const Resource* Current() const {
        if (static_cast<std::size_t>(Selected_) >= Matches_.size()) return nullptr;
        return &Inventory_.resources.at(Matches_[Selected_]);
    }

    void WipeFields() {
        Fields_->DetachAllChildren();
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
        Map_.Set({});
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
        }
        const auto* row = Current();
        if (row && row->id != Displayed_) {
            Displayed_ = row->id;
            Property_ = Command_ = 0;
            Properties_.clear();
            const auto width = std::clamp(Terminal::Size().dimx / 2 - 7, 18, 88);
            Wrap(Properties_, "ID  " + row->id, width);
            for (const auto& pair : row->attributes) Wrap(Properties_, pair.first + "  " + pair.second, width);
            Commands_.clear();
            for (const auto& cmd : row->actions) Commands_.push_back((cmd.danger ? "! " : "") + cmd.label);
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
            Fields_->Add(Renderer([label] { return text(label) | color(Utils::ConsoleStyle::Accent); }));
            if (field.type == "select") {
                input.options = field.options;
                input.options.insert(input.options.begin(), "Select a value");
                for (std::size_t j = 0; j < field.options.size(); ++j)
                    if (field.options[j] == field.value) input.selected = static_cast<int>(j + 1);
                Fields_->Add(Dropdown(&input.options, &input.selected));
            } else {
                InputOption options;
                input.contents = field.value;
                options.multiline = field.type == "textarea";
                options.password = field.type == "secret";
                Fields_->Add(ftxui::Input(&input.contents, field.label, options));
            }
        }
        Page_ = EditForm;
        if (!Inputs_.empty()) Fields_->ChildAt(1)->TakeFocus();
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
            values.push_back(input.selected ? input.options.at(input.selected) : input.contents);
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
                Notice_ = Inventory_.resources.empty() ? "No assigned resources." : "Select a resource. Enter moves to its actions.";
                const auto warnings = data.value("warnings", Json::array());
                for (const auto& warning : warnings)
                    Notice_ += "  " + SafeText(warning.get<std::string>(), 240);
                if (!warnings.empty() || Inventory_.resources.empty()) MapWarning_ = Notice_;
                Map_.Set(Index_.Build(Inventory_, Scope_));
                MapOpen_ = !Index_.targets.empty();
            } else if (Pending_ == Request::Review) {
                Review_ = ReadReview(data);
                Expires_ = Clock::now() + std::chrono::seconds(30);
                Page_ = Approval;
                ReviewPage_ = 0;
                ReviewPages_.clear();
                std::vector<std::string> lines;
                Wrap(lines, Review_.preview, std::clamp(Terminal::Size().dimx - 12, 24, 108));
                const auto height = std::clamp(Terminal::Size().dimy - 21, 2, 8);
                for (std::size_t n = 0; n < lines.size(); ++n) {
                    if (n % height == 0) ReviewPages_.emplace_back();
                    ReviewPages_.back().push_back(std::move(lines[n]));
                }
                CancelReview_->TakeFocus();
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

    Element OnRender() override {
        if (!Generation_ || Session_.OperatorSessionGeneration() != Generation_) {
            if (Upload_) Upload_->stop = true;
            Clear(Upload_ ? "Session ended. Sign in again and check the staged website. No release was confirmed."
                          : "Sign in again to manage this network.");
            return paragraph(Notice_);
        }
        if (First_) {
            First_ = false;
            Reload();
        }
        Poll();
        if (Page_ == Approval && Clock::now() >= Expires_) Clear("Approval expired. Refresh the network.");
        if (MapOpen_) {
            if (MapWarning_.empty()) return Map_.Render(8) | reflect(MapBounds_);
            return vbox({Map_.Render(9) | reflect(MapBounds_) | flex,
                         text(MapWarning_) | color(Utils::ConsoleStyle::Notice) | xflex});
        }
        Elements lines;
        if (Page_ == Browse) {
            Filter();
            if (!Index_.targets.empty()) {
                const auto server = Server_.empty() ? std::string{} : "   ·   Server " + Index_.servers.at(Server_);
                lines.push_back(text("F2  Topology   " + Scope_ + server + "   ·   " + std::to_string(Matches_.size()) + " / " +
                    std::to_string(Inventory_.resources.size()) + " resources   ·   " + std::to_string(Networks_.size() - 1) +
                    " networks") | color(Utils::ConsoleStyle::Accent));
            }
        } else if (Page_ == Approval || Page_ == EditForm) {
            lines.push_back(paragraph(Heading_) | ftxui::bold | color(Danger_ ? Utils::ConsoleStyle::Failure : Utils::ConsoleStyle::Accent));
        }
        if (Page_ == Approval) {
            Elements preview;
            for (const auto& part : ReviewPages_.at(ReviewPage_)) preview.push_back(text(part));
            lines.push_back(vbox(std::move(preview)) | borderRounded);
            lines.push_back(text("Expires in " + std::to_string(std::chrono::ceil<std::chrono::seconds>(
                Expires_ - Clock::now()).count()) + " seconds") | color(Utils::ConsoleStyle::Notice));
        } else if (Upload_) {
            const auto pct = Upload_->percent.load();
            lines.push_back(text("Uploading website   " + std::to_string(pct) + "%"));
            lines.push_back(gauge(static_cast<float>(pct) / 100.f));
            if (Upload_->throttled)
                lines.push_back(text("Gateway busy. Waiting to retry this block…") | color(Utils::ConsoleStyle::Notice));
        } else if (Page_ == Browse && Section_ > 0) {
            const auto& menu = Inventory_.sections.at(Section_ - 1);
            if (!menu.description.empty()) lines.push_back(paragraph(menu.description) | color(Utils::ConsoleStyle::Accent));
            if (Matches_.empty()) {
                const auto message = menu.empty.empty() ? "No matching resources in this selection." : menu.empty;
                const auto prefix = menu.state == "unavailable" ? "Unavailable. " : "";
                lines.push_back(paragraph(prefix + message) | color(Utils::ConsoleStyle::Notice));
            } else lines.push_back(paragraph(Notice_) | color(Utils::ConsoleStyle::Accent));
        } else if (Page_ == Browse && Matches_.empty() && !Inventory_.resources.empty()) {
            lines.push_back(text("No matching resources. Change the section or network.") | color(Utils::ConsoleStyle::Notice));
        } else lines.push_back(paragraph(Notice_) | color(Utils::ConsoleStyle::Accent));
        lines.push_back(ChildAt(0)->Render());
        return vbox(std::move(lines)) | yframe;
    }

    const Core::IAegisOperatorSession& Session_;
    const std::uint64_t Generation_;
    std::string Origin_, Scope_, Notice_, Displayed_, Heading_, SubmitLabel_;
    bool First_ = true, Danger_ = false;
    int Page_ = Browse;
    int Section_ = 0, Network_ = 0, Selected_ = 0, Property_ = 0, Command_ = 0;
    std::pair<int, int> Filters_{-1, -1};
    std::vector<std::string> Sections_, Networks_, NetworkIds_, Names_, Properties_, Commands_;
    std::vector<std::size_t> Matches_;
    std::vector<std::vector<std::string>> ReviewPages_;
    std::size_t ReviewPage_ = 0;
    Component ResourceList_, ActionPicker_, CancelReview_, FormButtons_, Fields_ = Container::Vertical({});
    std::vector<Entry> Inputs_;
    Inventory Inventory_;
    TopologyIndex Index_;
    Utils::Topology::View Map_;
    Box MapBounds_{};
    bool MapOpen_ = false;
    std::string Server_, MapWarning_;
    Review Review_;
    Clock::time_point Expires_{};
    Request Pending_ = Request::View;
    std::shared_ptr<Upload> Upload_;
    std::future<Core::SecureHttpsResponse> Reply_;
};
} // namespace

ftxui::Component BuildInfrastructureView(const Core::IAegisOperatorSession& session) {
    return ftxui::Make<InfrastructureView>(session);
}

} // namespace AegisDashboard

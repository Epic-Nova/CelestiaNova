#include "NetworkDashboard.h"

#include "Core/ExtensionRegistry.h"
#include "ExtensionSpecific/INetworkClientSession.h"
#include "../../Agents/HTTPAgent/Source/IHTTPAgent.h"
#include "Utils/ConsoleStyle.h"
#include <ftxui/component/component.hpp>
#include <ftxui/dom/elements.hpp>
#include <algorithm>
#include <chrono>
#include <future>
#include <set>

namespace AegisDashboard {
namespace {

using namespace ftxui;

std::string DisplayValue(const Json& value, std::size_t bytes) {
    const auto text = value.is_string() ? value.get<std::string>() : value.dump();
    auto display = SafeText(text, bytes);
    if (display.size() < text.size()) display += "...";
    return display;
}

struct InputField {
    std::string value;
    int selected = 0;
    std::vector<std::string> labels;
    std::vector<std::optional<Json>> choices;
};

struct CatalogAction {
    const Section& section;
    const Action& action;
};

using Columns = std::vector<std::pair<std::string, std::string>>;

bool IsDevelopmentDashboard() {
    const auto* value = std::getenv("CELESTIA_NETWORK_DASHBOARD_ENVIRONMENT");
    return value && std::string_view(value) == "development";
}

class Dashboard final : public ComponentBase {
public:
    explicit Dashboard(const Core::IAegisOperatorSession& session)
        : Session_(session), Client_(dynamic_cast<const Core::INetworkClientSession*>(&session)),
          Origin_(Client_ ? Client_->GatewayOrigin() : std::string{}),
          Development_(Client_ && (Client_->NetworkId() == "local-dev" || IsDevelopmentDashboard())),
          Generation_(session.OperatorSessionGeneration()) {
        Form_ = Container::Vertical({});
        auto catalog = Dropdown(&ActionLabels_, &SelectedAction_);
        auto operationButtons = Container::Horizontal({
            Button("Open operation", [this] { OpenOperation(); }, Utils::ConsoleStyle::Action()),
            Maybe(Button("Run read", [this] { Run(); }, Utils::ConsoleStyle::Action()), [this] { return Endpoint_ && IsRead(*Endpoint_); }),
            Maybe(Button("Review request", [this] { Run(); }, Utils::ConsoleStyle::Action()), [this] { return Endpoint_ && !IsRead(*Endpoint_); }),
            Maybe(Button("Confirm request", [this] { Confirm(); }, Utils::ConsoleStyle::Action(true)), [this] { return Proposal_.has_value(); }),
        });
        Add(Container::Vertical({
            Container::Horizontal({
                Button("Auth", [this] { Load(Publisher::Auth); }, Utils::ConsoleStyle::Action()),
                Button("CDN", [this] { Load(Publisher::Cdn); }, Utils::ConsoleStyle::Action()),
                Button("Refresh views", [this] { Load(Publisher_); }, Utils::ConsoleStyle::Action()),
            }),
            Maybe(catalog, [this] { return !Actions_.empty(); }),
            Maybe(operationButtons, [this] { return !Actions_.empty(); }),
            Maybe(Form_, [this] { return Form_->ChildCount() > 0; }),
            Maybe(Dropdown(&RowLabels_, &SelectedRow_), [this] { return Rows_.size() > 1; }),
        }));
    }

private:
    enum class Pending { None, Catalog, Endpoint, Invoke };

    Element OnRender() override {
        const auto generation = Session_.OperatorSessionGeneration();
        if (!Authorized(generation)) {
            Pending_ = Pending::None;
            ResetCatalog();
            return paragraph("Open Network Dashboard again after signing in as a network administrator.");
        }
        try {
            Complete();
        } catch (const std::exception&) {
            Pending_ = Pending::None;
            ResetCatalog();
            Status_ = "Gateway response unavailable or invalid. Refresh views before continuing.";
        }
        Elements elements{ChildAt(0)->Render(), paragraph(Status_) | color(Utils::ConsoleStyle::Accent)};
        if (!Columns_.empty()) {
            Elements columns;
            for (const auto& [key, label] : Columns_) {
                const auto* value = Rows_.empty() ? nullptr : PathValue(
                    Rows_[static_cast<std::size_t>(std::clamp(SelectedRow_, 0, static_cast<int>(Rows_.size()) - 1))], key);
                columns.push_back(vbox({text(label) | ftxui::bold, paragraph(value ? DisplayValue(*value, 320) : "-")}) |
                                  flex | borderLight);
            }
            elements.push_back(hbox(std::move(columns)));
        }
        if (!Result_.empty()) {
            elements.push_back(paragraph(Result_) | borderLight | size(HEIGHT, LESS_THAN, 12));
        }
        return vbox(std::move(elements)) | yframe;
    }

    void ResetForm() {
        Form_->DetachAllChildren();
        OpenedAction_ = -1;
        Inputs_.clear();
        Endpoint_.reset();
        ActiveAction_.reset();
        Proposal_.reset();
    }

    void ResetCatalog() {
        ResetForm();
        Sections_.clear();
        Actions_.clear();
        Contracts_.clear();
        ActionLabels_.clear();
        ActiveSection_.clear();
        SelectedAction_ = 0;
        ClearResult();
    }

    void ClearResult() {
        Rows_.clear();
        RowLabels_.clear();
        Columns_.clear();
        Result_.clear();
        SelectedRow_ = 0;
    }

    bool Authorized(std::uint64_t generation) const {
        return generation != 0 && generation == Generation_ && Client_ && !Origin_.empty() &&
               Client_->GatewayOrigin() == Origin_;
    }

    bool Dispatch(Core::SecureHttpsRequest request, Pending pending) {
        if (!Authorized(Session_.OperatorSessionGeneration())) return false;
        try {
            auto& registry = Core::ExtensionRegistry::Instance();
            if (!registry.IsExtensionLoaded("httpagent")) registry.LoadExtensionById("httpagent");
            auto* transport = dynamic_cast<Core::IHTTPAgent*>(registry.GetLoadedExtensionInstance("httpagent"));
            if (!transport) {
                Status_ = "The native HTTP Agent is unavailable.";
                return false;
            }
            Response_ = transport->DispatchSecureHttpsFuture(request);
        } catch (const std::exception&) {
            Status_ = "The request could not be dispatched. Refresh before retrying.";
            return false;
        }
        if (!Response_.valid()) {
            Status_ = "The request could not be queued. Refresh before retrying.";
            return false;
        }
        Pending_ = pending;
        Status_ = "Waiting for the gateway response...";
        return true;
    }

    void Load(Publisher publisher) {
        if (Pending_ != Pending::None) return;
        ResetCatalog();
        Publisher_ = publisher;
        if (Origin_.empty()) {
            Status_ = "Configure CELESTIA_NETWORK_DASHBOARD_ORIGIN with the Gateway origin.";
            return;
        }
        Core::SecureHttpsRequest request;
        request.url = Origin_ + DiscoveryPath + (publisher == Publisher::Cdn ? "?dashboard=cdn" : "?page=1&per_page=1");
        request.method = "GET";
        request.timeoutMs = 6000;
        request.maxResponseBytes = ResponseLimit;
        request.headers["Accept"] = "application/json";
        std::uint64_t generation = 0;
        if (!Session_.AuthorizeOperatorRequest(Origin_, request, generation) && publisher == Publisher::Auth) {
            Status_ = "Auth views require a valid Aegis Account session for this Gateway.";
            return;
        }
        Dispatch(std::move(request), Pending::Catalog);
    }

    void OpenOperation() {
        if (Pending_ != Pending::None || SelectedAction_ < 0 ||
            static_cast<std::size_t>(SelectedAction_) >= Actions_.size()) return;
        const auto& selected = Actions_[static_cast<std::size_t>(SelectedAction_)];
        if (ActiveSection_ != selected.section.id) ClearResult();
        ActiveSection_ = selected.section.id;
        ResetForm();
        OpenedAction_ = SelectedAction_;
        ActiveAction_ = selected.action;
        if (Publisher_ == Publisher::Cdn) {
            const auto available = Contracts_.find(ActiveAction_->operation);
            if (available != Contracts_.end()) ShowForm(available->second);
            return;
        }
        Core::SecureHttpsRequest request;
        request.url = Origin_ + DiscoveryPath + "/" + ActiveAction_->operation;
        request.method = "GET";
        request.timeoutMs = 6000;
        request.maxResponseBytes = ResponseLimit;
        request.headers["Accept"] = "application/json";
        std::uint64_t generation = 0;
        if (!Session_.AuthorizeOperatorRequest(Origin_, request, generation)) {
            Status_ = "Sign in with an authorized Aegis Account to open this operation.";
            return;
        }
        Dispatch(std::move(request), Pending::Endpoint);
    }

    void ShowCatalog(const Json& response) {
        if (Publisher_ == Publisher::Auth &&
            (!response.is_object() || response.value("schema_version", Json{}) != 1 ||
             response.value("route_binding", Json{}) != 1)) {
            Status_ = "The Gateway returned an unsupported Auth publication.";
            return;
        }
        const auto schema = response.find(Publisher_ == Publisher::Cdn ? "data" : "dashboard");
        if (schema == response.end()) {
            Status_ = "This session has no published dashboard views.";
            return;
        }
        Sections_ = DecodeDashboard(*schema);
        if (Publisher_ == Publisher::Cdn) {
            const auto operations = response.find("operations");
            if (operations == response.end() || !operations->is_array() || operations->size() > 6) {
                Status_ = "The Gateway returned an invalid CDN publication.";
                return;
            }
            for (const auto& operation : *operations) {
                const auto name = operation.find("operation");
                if (name == operation.end() || !name->is_string()) continue;
                if (auto contract = DecodeEndpoint(operation, Publisher_, *name)) {
                    Contracts_.emplace(contract->operation, std::move(*contract));
                }
            }
        }
        for (const auto& section : Sections_) {
            for (const auto& action : section.actions) {
                if (Publisher_ == Publisher::Cdn && !Contracts_.count(action.operation)) continue;
                ActionLabels_.push_back(section.label + " / " + action.label);
                Actions_.push_back({section, action});
            }
        }
        Status_ = Actions_.empty() ? "This session has no published dashboard views." : "Select and open an operation.";
    }

    std::optional<Json> FixedCdnInput(const Endpoint& endpoint, const Parameter& parameter) const {
        if (Publisher_ != Publisher::Cdn) return std::nullopt;
        if (parameter.name == "environment") return Json(Development_ ? "development" : "production");
        if (parameter.name == "deployment") return Json(Development_ ? "testing" : "release");
        if (parameter.name == "confirm" && parameter.location == "body" &&
            UsesPublishedAuthRoute(endpoint, Publisher_) && !IsRead(endpoint)) return Json(true);
        return std::nullopt;
    }

    void ShowForm(Endpoint endpoint) {
        if (!ActiveAction_ || ActiveAction_->operation != endpoint.operation) return;
        const auto& action = *ActiveAction_;
        Endpoint_ = std::move(endpoint);
        Inputs_.resize(Endpoint_->parameters.size());
        for (std::size_t index = 0; index < Inputs_.size(); ++index) {
            auto& input = Inputs_[index];
            const auto& parameter = Endpoint_->parameters[index];
            const auto hint = action.fields.find(parameter.name);
            const auto binding = action.bindings.find(parameter.name);
            std::string label = hint == action.fields.end() ? parameter.name : hint->second.label;
            label += " (" + parameter.location + (parameter.required ? ", required)" : ")");
            if (const auto fixed = FixedCdnInput(*Endpoint_, parameter)) {
                if (parameter.name != "confirm") {
                    Form_->Add(Renderer([label = label + " = " + fixed->get<std::string>()] { return text(label); }));
                }
                continue;
            }
            if (binding != action.bindings.end()) {
                Form_->Add(Renderer([label = std::move(label)] { return text(label + " from selected record"); }));
                continue;
            }
            Form_->Add(Renderer([label = std::move(label)] { return text(label) | ftxui::bold; }));
            if (hint != action.fields.end()) {
                for (const auto& [optionLabel, value] : hint->second.options) {
                    if (IsJsonType(value, parameter.type)) {
                        input.labels.push_back(optionLabel);
                        input.choices.emplace_back(value);
                    }
                }
            }
            if (!input.choices.empty()) {
                input.labels.insert(input.labels.begin(), "Select a value");
                input.choices.insert(input.choices.begin(), std::nullopt);
                Form_->Add(Dropdown(&input.labels, &input.selected));
            } else {
                InputOption options = InputOption::Default();
                options.placeholder = parameter.description.empty() ? parameter.type : parameter.description;
                options.multiline = hint != action.fields.end() && hint->second.widget == "textarea";
                Form_->Add(Input(&input.value, options));
            }
        }
        Status_ = Endpoint_->method + " " + Endpoint_->operation;
    }

    std::optional<Core::SecureHttpsRequest> CollectRequest(const Endpoint& endpoint, const Action& action) {
        if (endpoint.parameters.size() != Inputs_.size() || endpoint.operation != action.operation) {
            Status_ = "The operation changed. Open it again before submitting.";
            return std::nullopt;
        }
        const Json* row = Rows_.empty() ? nullptr :
            &Rows_[static_cast<std::size_t>(std::clamp(SelectedRow_, 0, static_cast<int>(Rows_.size()) - 1))];
        std::vector<std::optional<Json>> values;
        for (std::size_t index = 0; index < Inputs_.size(); ++index) {
            const auto& field = Inputs_[index];
            const auto& parameter = endpoint.parameters[index];
            const auto bound = action.bindings.find(parameter.name);
            if (auto fixed = FixedCdnInput(endpoint, parameter)) {
                values.push_back(std::move(fixed));
            } else if (bound != action.bindings.end()) {
                const auto* value = row ? PathValue(*row, bound->second) : nullptr;
                if (!value || !IsJsonType(*value, parameter.type)) {
                    Status_ = "Select a record with a valid " + bound->second + " value.";
                    return std::nullopt;
                }
                values.emplace_back(*value);
            } else if (!field.choices.empty()) {
                values.push_back(field.choices[static_cast<std::size_t>(std::clamp(
                    field.selected, 0, static_cast<int>(field.choices.size()) - 1))]);
            } else if (field.value.empty()) {
                values.emplace_back(std::nullopt);
            } else if (field.value.size() > 4096) {
                Status_ = "Input exceeds the field size limit.";
                return std::nullopt;
            } else {
                values.emplace_back(parameter.type == "string" ? Json(field.value) : ParseJson(field.value));
            }
        }
        std::string error;
        auto request = BuildRequest(Origin_, endpoint, Publisher_, values, error);
        if (!request) {
            Status_ = error.empty() ? "The operation parameters were rejected." : std::move(error);
        }
        return request;
    }

    void Run() {
        if (Pending_ != Pending::None || !CurrentAction() || !Endpoint_ || !ActiveAction_) return;
        const auto& endpoint = *Endpoint_;
        const auto& action = *ActiveAction_;
        Proposal_.reset();
        auto request = CollectRequest(endpoint, action);
        if (!request) return;
        if (!IsRead(endpoint)) {
            Proposal_ = std::move(request);
            Status_ = "Confirm write to submit the reviewed " + endpoint.method + " request for " + endpoint.operation + ".";
            return;
        }
        Invoke(std::move(*request), endpoint, action);
    }

    void Confirm() {
        if (!Proposal_ || Pending_ != Pending::None) return;
        auto reviewed = std::move(*Proposal_);
        Proposal_.reset();
        if (!CurrentAction() || !Endpoint_ || !ActiveAction_) return;
        const auto& endpoint = *Endpoint_;
        const auto& action = *ActiveAction_;
        auto request = CollectRequest(endpoint, action);
        if (!request) return;
        if (request->url != reviewed.url || request->method != reviewed.method || request->body != reviewed.body) {
            Status_ = "The request changed. Review it again before submitting.";
            return;
        }
        Invoke(std::move(*request), endpoint, action);
    }

    bool CurrentAction() {
        if (OpenedAction_ == SelectedAction_) return true;
        Proposal_.reset();
        Status_ = "The selected operation changed. Open it again before submitting.";
        return false;
    }

    void Invoke(Core::SecureHttpsRequest request, const Endpoint& endpoint, const Action& action) {
        std::uint64_t generation = 0;
        const bool publicCdn = Publisher_ == Publisher::Cdn && !endpoint.authenticationRequired;
        const bool authorized = endpoint.operation != "cdn.assets.list" &&
            Session_.AuthorizeOperatorRequest(Origin_, request, generation);
        if (!publicCdn && !authorized) {
            Status_ = "This operation requires an authorized Aegis Account session.";
            return;
        }
        if (!IsRead(endpoint) || action.kind == "list") ClearResult();
        else Result_.clear();
        Dispatch(std::move(request), Pending::Invoke);
    }

    void Complete() {
        if (Pending_ == Pending::None || !Response_.valid() ||
            Response_.wait_for(std::chrono::seconds(0)) != std::future_status::ready) return;
        const auto pending = Pending_;
        Pending_ = Pending::None;
        const auto response = Response_.get();
        if (!response.transportSucceeded || response.statusCode < 200 || response.statusCode >= 300) {
            if (response.statusCode == 401 || response.statusCode == 403) {
                ResetCatalog();
                Status_ = "The Gateway denied access. Sign in or request the required permissions.";
            } else {
                Status_ = response.transportSucceeded ?
                    "Gateway request failed (HTTP " + std::to_string(response.statusCode) + ")." :
                    "The Gateway could not be reached using the configured transport.";
            }
            return;
        }
        // The user can change the selection while the gateway is replying.
        // Never attach an old contract or its records to a different action.
        if (pending != Pending::Catalog && (!ActiveAction_ || OpenedAction_ != SelectedAction_)) {
            ResetForm();
            ClearResult();
            Status_ = pending == Pending::Invoke ?
                "The selection changed after submission. Check the original operation before retrying." :
                "The selection changed while loading. Open the selected operation again.";
            return;
        }
        if (pending == Pending::Invoke) {
            if (!Endpoint_ || (UsesPublishedAuthRoute(*Endpoint_, Publisher_) &&
                              response.publishedOperation != Endpoint_->operation)) {
                Status_ = "The Gateway did not confirm the published operation.";
                return;
            }
            if (response.statusCode == 204 || Endpoint_->method == "HEAD") {
                Status_ = "Operation completed.";
                return;
            }
        }
        const auto document = ParseJson(response.body);
        if (!IsJsonMediaType(response.contentType) || document.is_discarded()) {
            Status_ = "The Gateway returned an invalid JSON response.";
            return;
        }
        if (pending == Pending::Catalog) {
            ShowCatalog(document);
        } else if (pending == Pending::Endpoint && ActiveAction_) {
            const auto data = document.find("data");
            auto endpoint = !document.is_object() || document.value("schema_version", Json{}) != 1 ||
                data == document.end() ? std::nullopt :
                DecodeEndpoint(*data, Publisher_, ActiveAction_->operation);
            if (endpoint) ShowForm(std::move(*endpoint));
            else Status_ = "The selected operation has no supported published contract.";
        } else if (pending == Pending::Invoke && ActiveAction_) {
            ShowResult(document, *ActiveAction_);
        }
    }

    void ShowResult(const Json& response, const Action& action) {
        const auto* result = PathValue(response, action.resultPath);
        if (!result) {
            Status_ = "Operation completed. The published result field was absent.";
            return;
        }
        Status_ = "Operation completed.";
        auto columns = action.columns;
        if (columns.empty() && result->is_array()) {
            columns = BoundColumns(*result);
        }
        if (columns.empty() || (!result->is_array() && !result->is_object())) {
            Result_ = DisplayValue(*result, 4000);
            return;
        }
        ClearResult();
        Columns_ = std::move(columns);
        const auto addRow = [this](const Json& row) {
            if (!row.is_object()) return;
            Rows_.push_back(row);
            const auto* name = PathValue(row, Columns_.front().first);
            RowLabels_.push_back(std::to_string(Rows_.size()) + ". " + (name ? DisplayValue(*name, 80) : "Record"));
        };
        if (result->is_array()) {
            for (const auto& row : *result) {
                if (Rows_.size() == 50) break;
                addRow(row);
            }
        } else {
            addRow(*result);
        }
        Status_ = Rows_.empty() ? "No records on this page." : std::to_string(Rows_.size()) + " records on this page.";
    }

    Columns BoundColumns(const Json& records) const {
        const auto end = records.begin() + static_cast<std::ptrdiff_t>(std::min(records.size(), std::size_t{50}));
        if (records.begin() == end) return {};
        Columns columns;
        std::set<std::string> keys;
        for (const auto& published : Actions_) {
            if (published.section.id != ActiveSection_) continue;
            for (const auto& binding : published.action.bindings) {
                const auto& key = binding.second;
                if (keys.insert(key).second && std::any_of(records.begin(), end, [&](const Json& record) {
                    const auto* value = PathValue(record, key);
                    return value && !value->is_null();
                })) {
                    columns.emplace_back(key, key);
                    if (columns.size() == 12) return columns;
                }
            }
        }
        return columns;
    }

    const Core::IAegisOperatorSession& Session_;
    const Core::INetworkClientSession* Client_;
    const std::string Origin_;
    const bool Development_;
    std::uint64_t Generation_;
    Publisher Publisher_ = Publisher::Auth;
    Pending Pending_ = Pending::None;
    std::future<Core::SecureHttpsResponse> Response_;
    std::string Status_ = "Select Auth or CDN to load the Gateway publication.";
    std::vector<Section> Sections_;
    std::vector<CatalogAction> Actions_;
    std::string ActiveSection_;
    std::map<std::string, Endpoint> Contracts_;
    std::vector<std::string> ActionLabels_, RowLabels_;
    int SelectedAction_ = 0, SelectedRow_ = 0, OpenedAction_ = -1;
    Component Form_;
    std::optional<Action> ActiveAction_;
    std::optional<Endpoint> Endpoint_;
    std::vector<InputField> Inputs_;
    std::optional<Core::SecureHttpsRequest> Proposal_;
    std::vector<Json> Rows_;
    Columns Columns_;
    std::string Result_;
};

} // namespace

Component BuildInfrastructureView(const Core::IAegisOperatorSession& session);

Component BuildView(const Core::IAegisOperatorSession& session) {
    auto selected = std::make_shared<int>(0);
    auto switcher = Toggle(std::vector<std::string>{"Infrastructure", "Auth & CDN"}, selected.get());
    auto infrastructure = BuildInfrastructureView(session);
    auto contents = Container::Tab({infrastructure, Make<Dashboard>(session)}, selected.get());
    auto navigation = Container::Vertical({switcher, contents});
    contents->TakeFocus();
    auto view = Renderer(navigation, [selected, switcher, contents] {
        return vbox({switcher->Render(), separatorLight(), contents->Render() | flex});
    });
    return CatchEvent(view, [selected, switcher, infrastructure](Event event) {
        return *selected == 0 && switcher->Focused() && (event == Event::F2 || event == Event::Escape) &&
               infrastructure->OnEvent(event);
    });
}

} // namespace AegisDashboard

#include "NetworkDashboard.h"

#include "Core/ExtensionRegistry.h"
#include "ExtensionSpecific/INetworkClientSession.h"
#include "../../Agents/HTTPAgent/Source/IHTTPAgent.h"
#include "DashboardCanvas.h"
#include <algorithm>
#include <chrono>
#include <future>
#include <set>

namespace AegisDashboard {
namespace {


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

class Dashboard final {
public:
    explicit Dashboard(const Core::IAegisOperatorSession& session)
        : Session_(session), Client_(dynamic_cast<const Core::INetworkClientSession*>(&session)),
          Origin_(Client_ ? Client_->GatewayOrigin() : std::string{}),
          Development_(Client_ && (Client_->NetworkId() == "local-dev" || IsDevelopmentDashboard())),
          Generation_(session.OperatorSessionGeneration()) {}

    // True returns to the infrastructure browser, false leaves the dashboard.
    bool Browse(bool mouse) {
        while (Authorized(Session_.OperatorSessionGeneration())) {
            try {
                Complete();
            } catch (const std::exception&) {
                Pending_ = Pending::None;
                ResetCatalog();
                Status_ = "Gateway response unavailable or invalid. Refresh views before continuing.";
            }
            auto page = Canvas::Form("Auth & CDN", "Network dashboard", Status_, mouse);
            page["keys"] = {"f6"};
            Canvas::Action(page, "auth", "Auth", "Load authentication operations for this account.");
            Canvas::Action(page, "cdn", "CDN");
            Canvas::Action(page, "refresh", "Refresh views");
            if (!Actions_.empty()) {
                Canvas::Select(page, "operation", "Operation", ActionLabels_, SelectedAction_, true);
                Canvas::Action(page, "open", "Open operation");
                if (Rows_.size() > 1) Canvas::Select(page, "record", "Record", RowLabels_, SelectedRow_, true);
                if (Endpoint_) {
                    DescribeFields(page);
                    Canvas::Action(page, "invoke", IsRead(*Endpoint_) ? "Run read" : "Review request");
                    if (Proposal_) Canvas::Action(page, "confirm", "Confirm request");
                }
            }
            if (!Result_.empty()) Canvas::Field(page, "result", "Result", Result_, "text");
            if (!Rows_.empty()) {
                const auto& row = Rows_.at(SelectedRow_);
                std::size_t n = 0;
                for (const auto& [key, label] : Columns_) {
                    const auto* value = PathValue(row, key);
                    Canvas::Field(page, "column-" + std::to_string(n++), label,
                                  value ? DisplayValue(*value, 320) : "-", "text");
                }
            }
            Canvas::Action(page, "infrastructure", "Infrastructure", "F6   Return to network topology.");
            if (!focus_.empty()) {
                const auto& items = page.at("items");
                for (std::size_t i = 0; i < items.size(); ++i)
                    if (items.at(i).at("id") == focus_) page["index"] = i;
            }
            const auto response = Canvas::Guarded(Session_, Generation_, page, [&](const Json&) -> Json {
                if (Response_.valid() && Response_.wait_for(std::chrono::seconds(0)) == std::future_status::ready)
                    return {{"exit", "update"}};
                return Json::object();
            });
            const auto id = response.value("id", "esc");
            if (id == "expired" || id == "esc" || id == "quit") return false;
            if (id == "f6" || id == "infrastructure") return true;
            if (id == "update") continue;
            focus_ = id;
            SelectedRow_ = Canvas::Choice(response, "record", RowLabels_, SelectedRow_);
            const int action = Canvas::Choice(response, "operation", ActionLabels_, SelectedAction_);
            if (action != SelectedAction_) {
                SelectedAction_ = action;
                if (Pending_ == Pending::None) {
                    ResetForm();
                    Status_ = "Select and open an operation.";
                }
            }
            for (std::size_t i = 0; i < Inputs_.size(); ++i) {
                auto& input = Inputs_[i];
                const auto field = Canvas::FieldId(i);
                if (input.choices.empty()) input.value = Canvas::Value(response, field, input.value);
                else input.selected = Canvas::Choice(response, field, input.labels, input.selected);
            }
            try {
                if (id == "auth") Load(Publisher::Auth);
                else if (id == "cdn") Load(Publisher::Cdn);
                else if (id == "refresh") Load(Publisher_);
                else if (id == "open") OpenOperation();
                else if (id == "invoke") Run();
                else if (id == "confirm") Confirm();
            } catch (const std::exception&) {
                Proposal_.reset();
                Status_ = "Invalid input. Check the displayed fields.";
            }
        }
        return false;
    }

private:
    enum class Pending { None, Catalog, Endpoint, Invoke };

    void ResetForm() {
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
        Canvas::Unique(ActionLabels_);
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
            if (FixedCdnInput(*Endpoint_, parameter) || action.bindings.count(parameter.name)) continue;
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
                Canvas::Unique(input.labels);
            }
        }
        Status_ = Endpoint_->method + " " + Endpoint_->operation;
    }

    void DescribeFields(Json& page) const {
        const auto& action = *ActiveAction_;
        for (std::size_t i = 0; i < Inputs_.size(); ++i) {
            const auto& parameter = Endpoint_->parameters.at(i);
            const auto hint = action.fields.find(parameter.name);
            auto label = hint == action.fields.end() ? parameter.name : hint->second.label;
            label += " (" + parameter.location + (parameter.required ? ", required)" : ")");
            const auto id = Canvas::FieldId(i);
            const auto& input = Inputs_[i];
            if (const auto fixed = FixedCdnInput(*Endpoint_, parameter)) {
                if (parameter.name != "confirm") Canvas::Field(page, id, label, fixed->get<std::string>(), "text");
            } else if (action.bindings.count(parameter.name)) {
                Canvas::Field(page, id, label, "From selected record", "text");
            } else if (!input.choices.empty()) {
                Canvas::Select(page, id, label, input.labels, input.selected);
            } else {
                auto& field = Canvas::Field(page, id, label, input.value);
                field["placeholder"] = parameter.description.empty() ? parameter.type : parameter.description;
                field["multiline"] = hint != action.fields.end() && hint->second.widget == "textarea";
                field["secret"] = hint != action.fields.end() &&
                    (hint->second.widget == "secret" || hint->second.widget == "password");
            }
        }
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
    std::string focus_;
    std::optional<Action> ActiveAction_;
    std::optional<Endpoint> Endpoint_;
    std::vector<InputField> Inputs_;
    std::optional<Core::SecureHttpsRequest> Proposal_;
    std::vector<Json> Rows_;
    Columns Columns_;
    std::string Result_;
};

} // namespace

bool BrowseInfrastructure(const Core::IAegisOperatorSession& session, bool mouse);

void RunDashboard(const Core::IAegisOperatorSession& session, bool mouse) {
    const auto generation = session.OperatorSessionGeneration();
    while (generation && session.OperatorSessionGeneration() == generation) {
        if (!BrowseInfrastructure(session, mouse)) return;
        if (session.OperatorSessionGeneration() != generation || !Dashboard(session).Browse(mouse)) return;
    }
}

} // namespace AegisDashboard

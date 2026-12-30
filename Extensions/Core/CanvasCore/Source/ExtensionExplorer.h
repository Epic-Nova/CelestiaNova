#pragma once

#include "LocalManagementEditor.h"
#include "Core/ExtensionDescriptorJson.h"
#include "Core/ExtensionRegistry.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/IInfrastructurePlanner.h"
#include "ExtensionSpecific/ILocalIngressPolicy.h"
#include "ExtensionSpecific/IOrchestrationSurfaces.h"
#include "ExtensionSpecific/IPkceChallengeProvider.h"
#include "ExtensionSpecific/ISecureHttpTransport.h"
#include "ExtensionSpecific/ISignalCoreSurfaces.h"
#include "ExtensionSpecific/IValvePolicyProvider.h"
#include "ExtensionSpecific/IVerifiedArtifactTransport.h"

#include <algorithm>
#include <array>
#include <functional>
#include <string>
#include <vector>

// The terminal shell owns focus, mouse handling and the full-screen layout.
// This projection is also usable without a TTY, e.g. for contract tests.
namespace CanvasCore::ExtensionExplorer {
struct Row {
    std::string id, label, detail;
};
using Rows = std::vector<Row>;
using Show = std::function<std::string(const std::string&, const std::string&, const Rows&, int&, const std::string&)>;

inline std::string Text(std::string value) {
    // Module diagnostics must not control the terminal.
    if (value.size() > 320) value.resize(320);
    for (auto& ch : value) {
        const auto byte = static_cast<unsigned char>(ch);
        if (byte < 32 || byte == 127) ch = ' ';
    }
    return value;
}

inline std::string Health(IExtensionInterface* module) {
    if (!module) return "Not loaded";
    auto* provider = dynamic_cast<Core::INovaCapabilityProvider*>(module);
    if (!provider) return "Loaded. This extension has no health probe.";
    try {
        const auto snapshot = provider->GetHealthSnapshot();
        auto status = Text(snapshot.status);
        if (!snapshot.summary.empty()) status += " · " + Text(snapshot.summary);
        if (!snapshot.updatedAtUtc.empty()) status += "  " + Text(snapshot.updatedAtUtc);
        return status;
    } catch (...) { return "Health probe unavailable."; }
}

inline Rows Parameters(const nlohmann::json& manifest) {
    Rows rows;
    if (!manifest.contains("parameterSchema")) return rows;
    const auto& schema = manifest.at("parameterSchema");
    if (schema.value("schema_version", 0) != 1) return rows;
    for (const auto& group : {"required", "optional"}) {
        if (!schema.contains(group)) continue;
        for (const auto& field : schema.at(group)) {
            // Display names only. Do not fetch defaults, injected values,
            // environment variables, credential references or file contents.
            const auto key = Text(field.at("key").get<std::string>());
            const auto label = Text(field.value("label", key));
            rows.push_back({"input", label, key + " · " + group + " · " +
                Text(field.value("type", "input")) + (field.value("secret", false) ? " · protected" : "")});
        }
    }
    return rows;
}

inline Rows Capabilities(IExtensionInterface& module, const nlohmann::json& manifest) {
    Rows rows;
    const auto add = [&](const std::string& label, const std::string& detail) {
        rows.push_back({"capability", Text(label), Text(detail)});
    };
    if (auto* provider = dynamic_cast<Core::INovaCapabilityProvider*>(&module)) {
        const auto surface = provider->GetCapabilityDescriptor();
        for (const auto& entry : surface.serviceCapabilities) add(entry, surface.description);
        for (const auto& entry : surface.contentPacks) add(entry, "Content pack");
        for (const auto& entry : surface.telemetryStreams) add(entry, "Telemetry stream");
    } else if (manifest.contains("optional") && manifest.at("optional").contains("serviceCapabilities")) {
        for (const auto& entry : manifest.at("optional").at("serviceCapabilities"))
            add(entry.get<std::string>(), "Declared by the installed extension. Availability is not verified.");
    }
    if (dynamic_cast<Core::ISecureHttpTransport*>(&module))
        add("Secure HTTPS", "Loaded transport for authenticated HTTPS requests.");
    if (dynamic_cast<Core::IVerifiedArtifactTransport*>(&module))
        add("Verified downloads", "Loaded transport for integrity-checked artifacts.");
    return rows;
}

inline Rows Signals(Core::ISignalNotificationBus& bus) {
    std::uint64_t last = 0;
    const auto events = bus.ConsumeSignalNotifications(0, 512, last);
    std::array<unsigned, 5> counts{};
    for (const auto& event : events) {
        const auto index = static_cast<std::size_t>(event.Notification.Severity);
        if (index < counts.size()) ++counts[index];
    }
    Rows rows;
    // Event bodies may contain private account or service data.
    constexpr const char* labels[] = {"Information", "Success", "Warning", "Error", "Critical"};
    for (std::size_t i = 0; i < counts.size(); ++i)
        rows.push_back({"count", std::string(labels[i]) + "  " + std::to_string(counts[i]),
                        "Severity totals from " + std::to_string(events.size()) + " retained notifications. Last sequence " +
                        std::to_string(last) + "."});
    return rows;
}

inline void Inspect(const Show& show, const std::string& title, Rows rows) {
    rows.push_back({"back", "Back", "Close this view."});
    int cursor = 0;
    while (true) {
        const auto choice = show(title, "Details", rows, cursor, {});
        if (choice.empty() || choice == "back") return;
        const auto& row = rows.at(cursor);
        int close = 0;
        show(title, "Details", {{"back", "Close", row.detail}}, close, row.label);
    }
}

inline void Connections(const Show& show, const Core::ExtensionDescriptor& descriptor) {
    auto& registry = Core::ExtensionRegistry::Instance();
    Rows links;
    const auto add = [&](const std::string& id, const std::string& direction) {
        const auto* dep = registry.GetExtensionDescriptor(id);
        const auto state = !dep ? "Missing" : registry.IsExtensionLoaded(id) ? "Loaded" : "Not loaded";
        links.push_back({id, direction + "  " + Text(dep ? dep->name : id),
                         std::string(state) + (dep ? " · " + Text(dep->description) : "")});
    };
    for (const auto& id : descriptor.dependencies) add(id, "Uses");
    for (const auto& id : descriptor.extensionDependencies) add(id, "Runtime");
    for (const auto& dep : registry.ListExtensionDescriptors()) {
        const auto uses = [&](const auto& ids) { return std::find(ids.begin(), ids.end(), descriptor.id) != ids.end(); };
        if (uses(dep.dependencies) || uses(dep.extensionDependencies)) add(dep.id, "Used by");
    }
    const auto count = links.size();
    links.push_back({"back", "Back", "This view never starts a dependency."});
    int cursor = 0;
    while (true) {
        const auto choice = show(descriptor.name, "Connections", links, cursor,
                                 count ? "" : "No local dependencies or consumers.");
        if (choice.empty() || choice == "back") return;
        int close = 0;
        show(links.at(cursor).label, "Status", {{"back", "Close",
             registry.HasExtension(choice) ? Health(registry.GetLoadedExtensionInstance(choice)) : "Unavailable on this device."}}, close, {});
    }
}

inline void Profiles(const Show& show, const Core::ExtensionDescriptor& descriptor,
                     Core::IOrchestratorSetupProfileProvider& provider) {
    const auto depths = provider.GetSupportedProfileDepths();
    Rows profiles;
    for (const auto depth : depths) {
        using Depth = Core::SetupProfileDepth;
        const char* name = depth == Depth::Auto ? "Auto" : depth == Depth::Simple ? "Simple" :
                           depth == Depth::Advanced ? "Advanced" : "Expert";
        profiles.push_back({"view", name, "Preview the fields requested at this setup depth."});
    }
    profiles.push_back({"back", "Back", "Close setup profiles."});
    int cursor = 0;
    while (true) {
        const auto choice = show(descriptor.name, "Setup depth", profiles, cursor, {});
        if (choice.empty() || choice == "back") return;
        Core::SetupSurfaceRequest request;
        request.extensionId = descriptor.id;
        const auto draft = provider.BuildSetupSurface(request, depths.at(cursor));
        Rows fields;
        for (const auto& section : draft.sections)
            for (const auto& field : section.fields)
                fields.push_back({"field", Text(field.label), Text(section.title) +
                    (field.required ? " · required" : " · optional") + "  " + Text(section.description)});
        Inspect(show, profiles.at(cursor).label + " setup", std::move(fields));
    }
}

inline std::string Manage(const Show& show, const Row& tool, ILocalManagementEditor& editor, const LocalAccess& local) {
    int cursor = 0;
    const auto targets = editor.LocalEditTargets();
    if (targets.empty()) return "No local profile is ready. Prepare a profile first.";
    std::string target;
    if (targets.size() != 1 || !targets.front().empty()) {
        Rows profiles;
        for (const auto& id : targets) profiles.push_back({"profile", Text(id), "Choose this local profile."});
        profiles.push_back({"back", "Back", "Cancel profile selection."});
        if (show(tool.label, "Profile", profiles, cursor, {}) != "profile" || !local()) return {};
        target = targets.at(cursor);
    }
    cursor = 0;
    if (show(tool.label, "Local host", {{"back", "Cancel", "Leave this host unchanged."},
            {"open", "Open editor", "Review the draft and confirm Save in the editor to submit it."}},
            cursor, Text(target)) != "open" || !local()) return {};
    const auto result = editor.EditLocal(target, local);
    if (!local()) return {};
    if (result.outcome == EditOutcome::Cancelled) return "Draft discarded.";
    if (result.outcome == EditOutcome::Unchanged) return "No changes.";
    if (result.outcome == EditOutcome::Failed) return "Request failed. " + Text(result.summary);
    if (!result.entries.empty()) {
        Rows entries;
        for (const auto& entry : result.entries)
            entries.push_back({"result", Text(entry.first), Text(entry.second)});
        Inspect(show, tool.label, std::move(entries));
    }
    return Text(result.summary);
}

inline Row EditorTool(const std::string& id) {
    if (id == "corednsorchestrator")
        return {"edit", "Edit DNS zones", "Manage zones and records on the local primary. Revisions are checked on save."};
    if (id == "stalwartorchestrator")
        return {"edit", "Manage mail", "Select a deployed profile to manage domains, mailboxes and aliases."};
    if (id == "novafleetregistryservice")
        return {"edit", "Manage fleet", "List hosts, assign roles or reconcile through the elected primary."};
    if (id == "novapackageservice")
        return {"edit", "Manage packages", "Look up a release or publish an approved bundle."};
    return {};
}

inline void Explore(const Core::ExtensionDescriptor& descriptor, IExtensionInterface& module,
                    const nlohmann::json& manifest, const LocalAccess& local, const Show& show,
                    const std::function<void(Core::IInfrastructurePlanner&)>& launchPlan) {
    if (!local()) return;
    auto* planner = dynamic_cast<Core::IInfrastructurePlanner*>(&module);
    auto* editor = dynamic_cast<ILocalManagementEditor*>(&module);
    auto* profiles = dynamic_cast<Core::IOrchestratorSetupProfileProvider*>(&module);
    auto* lifecycle = dynamic_cast<Core::IOrchestratorInteractionLifecycleProvider*>(&module);
    auto* signals = dynamic_cast<Core::ISignalNotificationBus*>(&module);
    auto* policies = dynamic_cast<Core::IValvePolicyProvider*>(&module);
    auto* ingress = dynamic_cast<Core::ILocalIngressPolicy*>(&module);
    auto* pkce = dynamic_cast<Core::IPkceChallengeProvider*>(&module);
    auto* cli = dynamic_cast<Core::IExtensionCliProvider*>(&module);
    const auto tool = EditorTool(descriptor.id);
    Rows rows{{"status", "Refresh status", Health(&module)}};
    if (editor && !tool.id.empty()) rows.push_back(tool);
    if (planner && descriptor.id == "coreorchestrator")
        rows.push_back({"plan", "Plan infrastructure", "Open the deployment map and edit an InfraBoot plan."});
    if (signals) rows.push_back({"signals", "Recent signals", "Inspect notification counts by severity. Messages stay private."});
    if (profiles) rows.push_back({"profiles", "Setup profiles", "Compare configuration fields by depth."});
    if (lifecycle) rows.push_back({"lifecycle", "Lifecycle actions", "Review the available operations and approval requirements."});
    if (policies) rows.push_back({"policies", "Active rate limits", "List live policies without charging a request."});
    if (ingress) rows.push_back({"ingress", "Check ingress policy", "Check whether the local request policy is active."});
    if (pkce) rows.push_back({"pkce", "Test login challenge", "Generate and discard a local PKCE challenge without signing in."});
    Rows commands;
    if (cli) for (const auto& flag : cli->GetCliArgDescriptors()) {
        // This is the only legacy CLI operation. Never forward a selected
        // string, a manifest field or a user-supplied argument to a provider.
        if (descriptor.id == "dockerorchestrator" && flag.Flag == "docker-bootstrap" && !flag.RequiresValue)
            rows.push_back({"bootstrap", "Install Docker", "Start the restricted local installer after confirmation."});
        else commands.push_back({"reference", "--" + Text(flag.Flag), Text(flag.Description) +
                (flag.RequiresValue ? " Requires a value." : "") + " Run through the local CLI."});
    }
    const auto parameters = Parameters(manifest);
    const auto capabilities = Capabilities(module, manifest);
    if (!parameters.empty()) rows.push_back({"inputs", "Configuration inputs", "Required and optional settings. Values stay private."});
    if (!capabilities.empty()) rows.push_back({"capabilities", "Capabilities", "Inspect service features, telemetry and content packs."});
    rows.push_back({"links", "Connections", "Inspect local dependencies and the extensions using this module."});
    if (!commands.empty()) rows.push_back({"commands", "CLI reference", "Browse argument help. This list cannot execute commands."});
    rows.push_back({"about", "About this extension", Text(descriptor.description)});
    rows.push_back({"back", "Back", "Close this extension."});
    int cursor = 0;
    std::string notice;
    while (local()) {
        const auto choice = show(Text(descriptor.name), "Local module", rows, cursor, notice);
        if (!local() || choice.empty() || choice == "back") return;
        notice.clear();
        try {
            if (choice == "status") rows.front().detail = Health(&module);
            else if (choice == "plan" && planner && descriptor.id == "coreorchestrator") launchPlan(*planner);
            else if (choice == "edit" && editor && !tool.id.empty()) notice = Manage(show, tool, *editor, local);
            else if (choice == "signals" && signals) Inspect(show, "Recent signals", Signals(*signals));
            else if (choice == "profiles" && profiles) Profiles(show, descriptor, *profiles);
            else if (choice == "lifecycle" && lifecycle) {
                Rows operations;
                for (const auto& operation : lifecycle->GetInteractionLifecycleContract().actions)
                    operations.push_back({"operation", Text(operation.displayName), Text(operation.description) +
                        (operation.requiresElevation ? " · elevated" : "") +
                        (operation.requiresConfirmation ? " · confirmation required" : "")});
                Inspect(show, "Lifecycle actions", std::move(operations));
            } else if (choice == "policies" && policies) {
                Rows names;
                for (const auto& policy : policies->ListActivePolicies())
                    names.push_back({"policy", Text(policy), "Active policy on this host."});
                if (names.empty()) notice = "No active policies.";
                else Inspect(show, "Active rate limits", std::move(names));
            } else if (choice == "ingress" && ingress) {
                notice = ingress->IsLocalIngressPolicyActive() ? "Ingress policy active." : "Ingress policy disabled.";
            } else if (choice == "pkce" && pkce) {
                const auto probe = pkce->GeneratePkceChallenge();
                notice = probe && !probe->verifier.empty() && !probe->challenge.empty() ?
                         "Local challenge generated and discarded." : "Login challenge unavailable.";
            } else if (choice == "bootstrap" && cli && descriptor.id == "dockerorchestrator") {
                int confirm = 0;
                if (show("Install Docker", "Local host", {{"back", "Cancel", "Leave this host unchanged."},
                           {"install", "Install", "Run the restricted Docker bootstrap helper on this host."}},
                         confirm, {}) == "install" && local()) {
                    cli->ApplyCliArgs({{"docker-bootstrap", ""}});
                    notice = "Check the orchestrator log for the installation result.";
                }
            } else if (choice == "inputs") Inspect(show, "Configuration inputs", parameters);
            else if (choice == "capabilities") Inspect(show, "Capabilities", capabilities);
            else if (choice == "links") Connections(show, descriptor);
            else if (choice == "commands") Inspect(show, "CLI reference", commands);
            else if (choice == "about") {
                int close = 0;
                show(Text(descriptor.name), "About", {{"back", "Close", Text(
                     descriptor.longDescription.empty() ? descriptor.description : descriptor.longDescription)}}, close,
                     Text(descriptor.id) + " · " + Text(descriptor.version));
            }
        } catch (...) {
            // Provider exceptions can contain paths, service responses and secrets.
            notice = "Operation unavailable. Check this host's configuration and service status.";
        }
    }
}

template<typename Item, typename Picker, typename Planner>
void Run(const Core::ExtensionDescriptor& descriptor, IExtensionInterface& module, bool mouse,
         const LocalAccess& local, Picker pick, Planner plan) {
    if (!local()) return;
    const Show show = [&](const std::string& title, const std::string& mode, const Rows& rows,
                          int& cursor, const std::string& notice) -> std::string {
        if (!local()) return {};
        std::vector<Item> items;
        items.reserve(rows.size());
        for (const auto& row : rows) items.push_back({row.id, row.label, row.detail});
        const auto action = pick(title, mode, items, mouse, cursor, notice, "");
        return local() ? action : std::string{};
    };
    try {
        Explore(descriptor, module, Core::ExtensionDescriptorJson::LoadDescriptorJsonById(descriptor.id),
                local, show, [&](Core::IInfrastructurePlanner& planner) { plan(planner, mouse, local); });
    } catch (...) {
        int cursor = 0;
        show("Extension unavailable", "Local module",
             {{"back", "Back", "Check the installed descriptor and local providers."}}, cursor, {});
    }
}
} // namespace CanvasCore::ExtensionExplorer

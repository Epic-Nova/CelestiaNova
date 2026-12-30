// Offline snapshot of the native client menus and public Ubuntu example.
use super::Node;
#[rustfmt::skip]
pub const HOME: &[(&str, &str)] = &[
    ("Connect to network", "Choose a trusted gateway and sign in with Nova ID. Network administration requires a verified role."),
    ("Extensions", "Browse installed extensions, inspect their capabilities and open a local menu."),
    ("Plan", "Import an .infraboot file, edit services and set up an Ubuntu server. You can also create a local plan."),
    ("Options", "Set login retention, pointer navigation and extension launch confirmation."),
    ("Quit", "Close Celestia Nova."),
];
#[rustfmt::skip]
pub const OPTIONS: &[(&str, &str)] = &[
    ("Remember login", "Let KeyForge retain the approved session on this device. The gateway still checks your permissions."),
    ("Mouse navigation", "Preview details on hover and choose a row with a click. Keyboard navigation is always available."),
    ("Confirm extension launch", "Ask before loading an inactive extension in the local explorer."),
    ("Back", "Return to the previous menu."),
];
#[rustfmt::skip]
pub const EXTENSIONS: &[(&str, &str)] = &[
    ("AegisCore", "Extension  ·  aegiscore  ·  0.2.0  ·  AegisCore provides the trusted identity backbone for Celestia Nova, including account authentication flows, second-factor guardrails, secure token handling, and extension trust bootstrap for protected actions."),
    ("CanvasCore", "Extension  ·  canvascore  ·  0.1.0  ·  CanvasCore standardizes interactive workflow rendering for Celestia Nova, powering setup prompts, guided forms, and reusable extension UI primitives that keep orchestration experiences consistent."),
    ("ContentForge", "Extension  ·  contentforge  ·  0.1.0  ·  ContentForge manages extension-delivered scripts, templates, and content packs with version-aware fetch, validation, and local materialization hooks."),
    ("CoreOrchestrator", "Extension  ·  coreorchestrator  ·  0.1.0  ·  CoreOrchestrator defines shared orchestration patterns used across setup domains, including layered setup modes, migration and configuration routines, orchestrator-injected setup surfaces, and standardized interaction lifecycle checkpoints."),
    ("HTTPAgent", "Extension  ·  httpagent  ·  0.1.0  ·  HTTPAgent centralizes HTTP operations for extensions, including authenticated request execution, endpoint health probing, retry-aware calls, and response forwarding to higher-level orchestrators."),
    ("KeyForge", "Extension  ·  keyforge  ·  0.1.0  ·  KeyForge manages protected secrets and key material used across Celestia Nova workflows, including encrypted storage integration, controlled retrieval, and secure injection into setup pipelines."),
    ("NovaHttpTransportService", "Extension  ·  novahttptransportservice  ·  0.1.0  ·  Bounded HTTP and TLS transport for internal extensions and verified artifact acquisition."),
    ("PackageManagerAgent", "Extension  ·  packagemanageragent  ·  0.1.0  ·  PackageManagerAgent provides a unified interface for installing and managing system packages across macOS, Windows, and Linux."),
    ("PrivilegeEscalationAgent", "Extension  ·  privilegeescalationagent  ·  0.1.0  ·  PrivilegeEscalationAgent reports the current process administrator status and directs operators to OS-managed elevation."),
    ("SignalCore", "Extension  ·  signalcore  ·  0.1.0  ·  SignalCore provides event-driven notification pathways used by services and orchestrators, including CVE alert routing, host-status messaging, and extension-visible operational signals."),
    ("SyncForge", "Extension  ·  syncforge  ·  0.1.0  ·  SyncForge coordinates trusted update checks and rollout workflows for Celestia Nova, handling source synchronization, gated update stages, and update-state propagation to dependent components."),
    ("TerminalAgent", "Extension  ·  terminalagent  ·  0.1.0  ·  TerminalAgent provides a secure, centralized interface for other extensions to interact with the underlying host OS shell. It supports synchronous/asynchronous execution, output streaming, and process lifecycle management."),
];
#[rustfmt::skip]
pub const PLAN: &[Node] = &[
    Node { id: "mariadb", name: "MariaDB", layer: "Data", kind: "Native", host: "10.77.240.1", state: "Planned", detail: "Application databases", links: &["wireguard"] },
    Node { id: "postgresql", name: "PostgreSQL", layer: "Data", kind: "Native", host: "10.77.240.1", state: "Planned", detail: "Network, mail and DNS databases", links: &["wireguard"] },
    Node { id: "redis", name: "Redis", layer: "Data", kind: "Container", host: "10.77.240.1", state: "Planned", detail: "Shared cache and sessions", links: &["keyforge"] },
    Node { id: "keyforge", name: "KeyForge", layer: "Data", kind: "Container", host: "10.77.240.1", state: "Planned", detail: "Keys and certificates", links: &["wireguard"] },
    Node { id: "wireguard", name: "WireGuard", layer: "Control", kind: "Native", host: "10.77.240.1", state: "Planned", detail: "Private network access", links: &[] },
    Node { id: "celestia", name: "Celestia Primary", layer: "Control", kind: "Container", host: "10.77.240.1", state: "Planned", detail: "Service orchestration", links: &["postgresql", "redis", "keyforge", "rabbitmq"] },
    Node { id: "auth-api", name: "Auth API", layer: "Control", kind: "Container", host: "10.77.240.1", state: "Configured", detail: "Identity and permissions", links: &["mariadb", "redis", "keyforge", "provider-host"] },
    Node { id: "provider-host", name: "Provider Host", layer: "Control", kind: "Container", host: "10.77.240.1", state: "Planned", detail: "Authentication providers", links: &["keyforge"] },
    Node { id: "coredns", name: "CoreDNS", layer: "Control", kind: "Container", host: "10.77.240.1", state: "Planned", detail: "Authoritative DNS", links: &["postgresql", "redis", "celestia"] },
    Node { id: "rabbitmq", name: "RabbitMQ", layer: "Services", kind: "Container", host: "10.77.240.1", state: "Planned", detail: "Message broker", links: &["keyforge"] },
    Node { id: "fleet-registry", name: "Fleet Registry", layer: "Services", kind: "Container", host: "10.77.240.1", state: "Planned", detail: "Host and release assignments", links: &["celestia"] },
    Node { id: "package-service", name: "Package Service", layer: "Services", kind: "Container", host: "10.77.240.1", state: "Planned", detail: "Update distribution", links: &["celestia"] },
    Node { id: "stalwart", name: "Stalwart", layer: "Services", kind: "Container", host: "10.77.240.1", state: "Planned", detail: "Mail server", links: &["postgresql", "keyforge"] },
    Node { id: "everything-gorgeous-api", name: "Everything Gorgeous API", layer: "Services", kind: "Container", host: "10.77.240.1", state: "Missing", detail: "Missing Domain", links: &["mariadb", "auth-api"] },
    Node { id: "portfolio-api", name: "Portfolio API", layer: "Services", kind: "Container", host: "10.77.240.1", state: "Missing", detail: "Missing Commit, Domain", links: &["mariadb", "auth-api"] },
    Node { id: "gateway", name: "Gateway", layer: "Edge", kind: "Container", host: "10.77.240.1", state: "Planned", detail: "Request routing", links: &["postgresql", "redis", "keyforge", "celestia", "auth-api"] },
    Node { id: "network-portal", name: "Network Portal", layer: "Edge", kind: "Container", host: "10.77.240.1", state: "Configured", detail: "Network administration", links: &["auth-api", "gateway"] },
    Node { id: "portal-tls", name: "Portal TLS", layer: "Edge", kind: "Native", host: "10.77.240.1", state: "Planned", detail: "Private HTTPS access", links: &["wireguard", "network-portal"] },
    Node { id: "novaverse", name: "Novaverse", layer: "Edge", kind: "Container", host: "10.77.240.1", state: "Configured", detail: "Website", links: &["mariadb", "redis", "auth-api"] },
    Node { id: "document-center", name: "Document Center", layer: "Edge", kind: "Container", host: "10.77.240.1", state: "Configured", detail: "Documentation", links: &["auth-api"] },
    Node { id: "portfolio-web", name: "Portfolio", layer: "Edge", kind: "Container", host: "10.77.240.1", state: "Missing", detail: "Missing Commit, Domain", links: &["portfolio-api"] },
    Node { id: "studio-web", name: "Studio", layer: "Edge", kind: "Container", host: "10.77.240.1", state: "Missing", detail: "Missing Repository, Commit, Domain, Container port", links: &["gateway"] },
];
#[rustfmt::skip]
pub const MESH: &[Node] = &[
    Node { id: "network/internal", name: "Core network", layer: "Internal", kind: "Network", host: "", state: "unknown", detail: "Internal infrastructure", links: &[] },
    Node { id: "network/first", name: "Epic Nova", layer: "First party", kind: "Network", host: "", state: "unknown", detail: "First party network", links: &["network/internal"] },
    Node { id: "host/blue", name: "blue", layer: "First party", kind: "Server", host: "blue", state: "unknown", detail: "west · first", links: &["network/first"] },
    Node { id: "auth-api", name: "auth-api · blue", layer: "First party", kind: "auth-api", host: "blue", state: "healthy", detail: "Identity and permissions", links: &["host/blue"] },
    Node { id: "network/studio", name: "Studio lab", layer: "Second party", kind: "Network", host: "", state: "unknown", detail: "Community infrastructure", links: &["network/first"] },
    Node { id: "network/example", name: "Example project", layer: "Third party", kind: "Network", host: "", state: "unknown", detail: "Isolated hosting", links: &["network/first"] },
];

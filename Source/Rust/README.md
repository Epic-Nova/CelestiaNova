# Rust-Extensions für Celestia Nova

Der [Gateway-Dienst](../../Extensions/Services/Infrastructure/NovaGatewayService/README.md) verwendet die Schnittstelle **v2**. Die Extension enthält ausschließlich Rust-Quellen für die Laufzeit. CMake erzeugt die gemeinsame Modulfabrik im Build-Verzeichnis. Sie übersetzt zwischen den nativen Celestia-Interfaces und der [versionierten Aufruftabelle](celestia-sdk/src/dependencies.rs). HTTP, TLS, Autorisierung, Routing, Workload- und Providerlogik liegen in Rust.

## Einen Dienst anlegen

1. Im Extension-Deskriptor die ID, Bibliothek und die benötigten `dependencies` bzw. `extensionDependencies` eintragen. Optionale `rustService.capabilities` und `rustService.healthEndpoints` stehen wie im [Gateway-Deskriptor](../../Extensions/Services/Infrastructure/NovaGatewayService/NovaGatewayService.json) unter `optional`. Nur die tatsächlich benötigten Module deklarieren.
2. Unter `Source/Rust` die [Cargo-Konfiguration](../../Extensions/Services/Infrastructure/NovaGatewayService/Source/Rust/Cargo.toml) mit eigenem Paketnamen anlegen. `[package.metadata.celestia]` mit `abi = 2` wählt die vom Build erzeugte Fabrik. `crate-type = ["staticlib"]` reicht für Dienste ohne eigene Testprogramme. `celestia-sdk` als relative Cargo-Abhängigkeit einbinden. Cargo-Ausgaben außerhalb von `Source` halten und `Cargo.lock` versionieren.
3. [Extension](celestia-sdk/src/dependencies.rs) implementieren und `celestia_sdk::export_extension!(MeinDienst)` einmal im Crate-Root aufrufen. `start` erhält eine kopierbare Tabelle. Die Extension beendet und verbindet alle Worker vor der Rückkehr aus `Drop`. Für `health` nur öffentliche, kurze Statusdaten zurückgeben.
4. Eine Datei `Source/Dependencies.cmake` wie [beim Gateway](../../Extensions/Services/Infrastructure/NovaGatewayService/Source/Dependencies.cmake) erstellen. `nova_rust_service` erhält Zielname, Cargo-Ordner und den Bibliotheksnamen mit Unterstrichen. `NOVA_RUST_MODULE` muss die eigene ID sein. Adapter für TLS und lokale Firewall nur bei Bedarf aktivieren. Vor dem Offline-Build `cargo fetch --locked` im Crate-Ordner ausführen und Celestia mit `-DNOVA_RUST_SERVICES=ON` konfigurieren.

## Abhängigkeiten aufrufen

`Dependencies::call` übergibt Ziel-ID, Operation, Nutzdaten und Ausgabekapazität. Die [Modulfabrik](NovaExtension.h) prüft die tatsächliche Abhängigkeitsliste des Aufrufers und verwendet ausschließlich bereits geladene Module. Der Provider entscheidet zusätzlich, welche Aktion er für diese Identität ausführt. Keine zweite Ausführung bei zu wenig Platz. Eingabe und Ausgabe sind jeweils auf 1 MiB begrenzt.

```rust
fn check(host: celestia_sdk::dependencies::Dependencies) -> Result<bool, String> {
    let status = host.call("keyforge", "health.v1", b"", 32)
        .map_err(|e| format!("KeyForge {e:?}"))?;
    Ok(status == b"healthy")
}
```

| Operation | Vertrag |
| --- | --- |
| `self` / `descriptor.path.v1` | Eigener Deskriptorpfad in UTF-8 |
| `health.v1` und `capabilities.v1` | Status als UTF-8 bzw. Fähigkeiten, Endpunkte und Telemetrie als JSON |
| `status.snapshot.v1` | Bereinigter Dienststatus des Snapshot-Providers |
| `cli.describe.v1` | Flags, Beschreibungen und Pflichtwerte eines CLI-Providers |
| `keyforge` / `certificate.ensure.v1` | JSON mit `hostname` und `scope`. Beide müssen der Betreiberfreigabe entsprechen. Rückgabe sind Pfade für Zertifikat und Schlüssel. |
| `valvecore` / `valve.policies.v1`, [`valve.buckets.v1`](ValveCluster/README.md) und `valve.check.v1` | Der [typisierte Adapter](celestia-sdk/src/valve.rs) überprüft beim Start das Regelwerk und bucht pro HTTP-Anfrage ein lokales Budget. |
| `novafirewallservice` / `ingress.evaluate.v1` | Die [Entwicklungsintegration](../../Extensions/Services/Infrastructure/NovaGatewayService/Source/Rust/src/local.rs) fragt die lokale Richtlinie je Anfrage ab. |
| Eigene Operationen | Der Rust-Provider implementiert `Extension::invoke(caller, operation, payload)`, der C++-Provider [INovaCallable](../Public/ExtensionSpecific/INovaCallable.h). Unbekannte oder nicht freigegebene Operationen ablehnen. |

Eine eingetragene Abhängigkeit allein veröffentlicht keine Methoden. Neue fachliche Operationen benötigen einen dokumentierten Vertrag auf Providerseite. Direkte C++-Objekte, beliebige Symbole, Speicherbesitz und Exceptions dürfen die Sprachgrenze nicht überschreiten. Native Erweiterungen im selben Prozess müssen vertrauenswürdig sein. Eine Aufruftabelle isoliert keinen fremden Programmcode. Die synchronen Provider-Aufrufe auf dem zeitkritischen Pfad kurz halten und blockierende Arbeit in einen begrenzten Worker auslagern.

## Verträglichkeit und Tests

Auch der [Eingangsdienst](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/README.md) verwendet die generische v2-Modulfabrik. Der [v1-Adapter](NovaRust.h) bleibt für ältere Module erhalten.

```sh
cargo test --manifest-path celestia-sdk/Cargo.toml --lib
cargo test --manifest-path Admission/Cargo.toml --locked --lib
```

Der [Integrationstest](../../Extensions/Services/Infrastructure/NovaGatewayService/Tests/InstalledGatewayTests.py) lädt die installierte v2-Extension über Celestia und prüft mit einer temporären CA das Zertifikat, den HTTPS-Katalog, erlaubte und abgelehnte Firewall-Anfragen sowie das Beenden. Dafür die Laufzeit inklusive KeyForge, Firewall und lokalem Auth-Provider in einem isolierten Linux-Netz ohne Dienste auf 80, 8000 und 9081 schreibgeschützt bereitstellen. Auch alle übergeordneten Verzeichnisse müssen für den Dienstbenutzer schreibgeschützt sein. Das Testprogramm als unprivilegierter Benutzer mit dem Installationsordner als einzigem Argument starten.

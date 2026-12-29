# Rust-Dienste für Celestia Nova

Der [Rust-Eingangsdienst](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/README.md) ist eine vollständige Referenz für einen Dienst. Der Laufzeitcode liegt in Rust. Der kleine C++-Adapter registriert die Extension in Celestia und übersetzt die vorhandenen Provider-Aufrufe.

## Einen Dienst anbinden

1. Einen Service mit eigenem JSON-Deskriptor und den konkret benötigten Abhängigkeiten anlegen. Unter `Source/Rust` eine Cargo-Library mit `edition = "2021"`, `rust-version = "1.85"` und `crate-type = ["staticlib"]` definieren. Als lokale Abhängigkeit `celestia-sdk` aus [diesem Verzeichnis](celestia-sdk/Cargo.toml) eintragen. Das Lockfile versionieren.
2. [Service](celestia-sdk/src/lib.rs) implementieren und `celestia_sdk::export_service!(MyService)` aufrufen. `start` erhält nur für diesen Aufruf eine geliehene Host-Tabelle. Fehler ohne Zugangsdaten zurückgeben. `health` liefert Bereitschaft und eine kurze, öffentliche Statuszeile. `Drop` beendet alle Tasks und wartet auf alle Threads, bevor die Bibliothek entladen wird.
3. In `Source/Dependencies.cmake` das [CMake-Modul](NovaRust.cmake) einbinden und `nova_rust_service(${NOVA_PLUGIN_TARGET_NAME} "${CMAKE_CURRENT_LIST_DIR}/Rust" my_service)` aufrufen. Der Bibliotheksname entspricht dem von Cargo mit Unterstrichen. Jede Extension bindet ihre eigene statische Bibliothek. Der Dienst verwendet die unveränderte native Modulfabrik.
4. Über [NovaRust::Service](NovaRust.h) die Methoden `Start`, `Health` und `Stop` in den Lebenszyklus einbinden. Der Adapter serialisiert den Handle-Zugriff. Beispiel für Provider und Zertifikatfreigabe in [NovaLoadBalancerService.cpp](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/Source/NovaLoadBalancerService.cpp).

## Vertrag v1

Version und Größe müssen übereinstimmen. Der Adapter stellt gültige Funktionszeiger für beide Operationen bereit. Die C-Grenze transportiert Ganzzahlen, Größen, Bytepuffer und einen opaken Handle. Ein C++-Provider prüft die erlaubte Extension bzw. den Namen und Zweck eines Zertifikats. Private Schlüsselpfade dürfen ausschließlich an den freigegebenen Dienst gehen. Das ist eine Vertrauensgrenze innerhalb eines Prozesses, keine Sandbox. Fehler und Panics dürfen den Sprachwechsel nicht überschreiten. Bei einer inkompatiblen Änderung neue Symbole und einen neuen Vertrag einführen.

Die erste Fassung deckt Start, Stopp, Status und KeyForge-Zertifikatpfade ab. CanvasCore, CLI-Befehle, dynamisch entdeckte C++-Interfaces und Orchestrator-Callbacks brauchen bei Bedarf weitere explizite Adapter. Der eigenständige [Gateway-Scheduler](../../Extensions/Services/Infrastructure/NovaGatewayService/Source/Rust/src/lib.rs) hat einen separaten, schmaleren Vertrag für die Auswahl freigegebener Slots.

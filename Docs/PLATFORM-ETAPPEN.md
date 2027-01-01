# Arbeitsplan für das Developer Portal

Die Etappen werden anhand von Tests und überprüfbaren Artefakten abgeschlossen. Ein lokaler Test ist keine Produktionsabnahme. Das gemeinsame Celestia-Update wartet auf die Freigabe des Betreibers.

| Etappe | Prüfkriterium | Stand |
|---|---|---|
| 1 Bestand | Controller, veröffentlichte Operationen, Rollen, Ansichten, Storage, Paketdienst und Fleet abgleichen | [geprüft](AUTH-ABGLEICH.md) |
| 2 Auth | Katalog synchronisieren, Zugriffe auf Felder und Ressourcen prüfen, eigene OAuth-Clients verwalten | 26 Tests, 431 Prüfungen |
| 3 Portal | Aufgabenbezogene Auth-Ansichten, anpassbare Übersicht, reale Kennzahlen und Netzfilter | 43 Portaltests bestanden |
| 4 Erweiterungen | Private Einzelrepos, Komponenten, TypeScript-Hooks, isolierte Ausführung, Paketprüfung, Partnergrenzen | 5 lokale Repos und Isolation geprüft, GitHub-Anlage offen |
| 5 Veröffentlichung | Storage-Steuerung, direkte Übertragung, CDN, Freigabe, Signatur und Package-CLI | CLI, Signatur und Transfer lokal geprüft |
| 6 Provisionierung | Manuelle und automatische Platzierung, Provider, Limits, Vorschau, Bereitstellung und Status | [38 lokale Tests](../Tools/DeploymentKit/PLACEMENT.md), Provider simuliert |
| 7 Abnahme | Integrationsprüfungen, Anleitung, Git-Abgleich, getrennte Liste offener Live-Tests | offen |

## Entscheidungen

- Eine Dashboard-Erweiterung hat ein eigenes privates Repository. Ein versioniertes Extension-Paket enthält zugehörige Inhalte und separat ladbare Webartefakte.
- Developer veröffentlichen privat. Trusted Developer benötigen eine Umgebungsfreigabe. Produktion braucht Release Manager und Signatur. Neue Rollen werden ohne implizite zusätzliche Rechte angelegt.
- Berechtigungen berücksichtigen Netzwerk, Umgebung, Deployment und Ressource. Leserechte, Schreibrechte und Ausführung sind unabhängig. Discovery schlägt Rechte vor und erteilt keine.
- Entwickler verwalten ihre eigenen OAuth-Clients innerhalb einer Positivliste. Sensible Scopes brauchen eine ausdrückliche Freigabe.
- Autoscaling ist aus. Bei expliziter Freigabe gelten harte Planlimits, vor AWS zuerst vorhandene Hosts und Proxmox prüfen. EC2 stellt Rechenleistung bereit, S3 speichert Objekte.
- Second-Party-Erweiterungen laufen nur in den freigegebenen Netzen. Auch signierte Skripte erhalten keine Bearer-Tokens, Cookies oder beliebigen API-Zugriff.
- Die Oberfläche verwendet die NovaVerse-Typografie und gibt der Aufgabe den Platz. Eine Kontenverwaltung, ein Zonen-Editor und eine Deployment-Ansicht sollen sich unterschiedlich bedienen lassen.

## Auth

Die [Anleitung für Entwicklerzugriff](https://github.com/Epic-Nova/Auth-API/blob/feature/gateway-token-context/DEVELOPER-ACCESS.md) enthält die Reihenfolge für Migration, Katalog und Schema. Der Discovery-Befehl ermittelt 244 Routeneinträge und 926 Rechte. Die Feldrichtlinien sind zusätzliche Einschränkungen auf Bearer-Routen und müssen pro Operation eingerichtet werden. Für Trusted Developer gelten bis zur Freigabe weiterer Scopes dieselben OAuth-Grenzen wie für Developer. 20 neue Rollen werden angelegt, ohne sie Konten zuzuweisen.

## Web-Erweiterungen

Jede Erweiterung hat eine eigene Git-Historie. Die fünf Repos heißen Nova-Dashboard-Auth, Nova-Dashboard-DNS, Nova-Dashboard-VPN, Nova-Dashboard-Sites und Nova-Dashboard-Services. Das Archiv mit den Quellbundles enthält import_dashboard_repos.sh. Der Aufruf ohne Parameter stellt die Repos lokal wieder her. Mit --publish legt der Import die Repos privat in Epic-Nova an und prüft die Sichtbarkeit vor dem Push. Dem Cloud-GitHub-Zugang fehlt das Recht, Repos anzulegen.

Die Web Foundation stellt die Funktionen defineDashboard und runDashboardHook bereit. Ein Hook erhält ausschließlich IDs, Anzahlen und Auswahlzustände für seine Oberfläche. Er liefert Hinweise, Balken, Kennzahlen oder fokussierbare Verweise. Weder HTML noch frei ausführbare Aktionen werden übernommen. Die Browserprüfung läuft mit node scripts/check-dashboard-isolation.mjs. Verbindungsfehler lassen die Standardansicht bedienbar.

## Auslieferung

[Pakete, Storage, KeyForge und CDN](../Tools/DeploymentKit/DASHBOARD-RELEASE.md) beschreiben den privaten Rollout. Der lokale Test verwendet echte TLS-Verbindungen mit simuliertem Objektspeicher. Öffentliche DNS-Einträge, produktive Schlüssel und Cloudzugänge wurden nicht verändert.

## Desktop und Freigabeweg – vereinbarte Regeln

**A · Desktop.** Ein kleiner Hintergrundclient zeigt Projekte, aktive lokale Dienste, VPN-Status, Gäste, nächste Rücksetzung und den nächsten zulässigen Veröffentlichungsschritt. Ein Projekt erhält Zugang zu seinem Entwicklungsnetz. Wenn Auth und Gateway parallel lokal laufen, ersetzen sie gemeinsam genau diese beiden Dienste für diesen Arbeitsbereich. Die übrigen Abhängigkeiten kommen aus der bedarfsgesteuerten, selbst gehosteten Testumgebung. Bei einem lokalen Ausfall muss der Client den Fehler anzeigen. Er darf die Anfrage nicht unbemerkt an Produktion leiten.

**B · Isolation und Daten.** Jeder Arbeitsbereich beginnt privat. Eingeladene Entwickler erhalten befristeten Zugriff mit eigener Identität. Die Datenbanken des Arbeitsbereichs werden alle sieben Tage mit Migrationen und Testdaten neu aufgebaut. Verbundene Projekte werden gemeinsam zurückgesetzt. Der Start eines konfigurierten Dienstes weckt die Umgebung. Nach 30 inaktiven Minuten pausiert die Rechenleistung. Die Daten bleiben bis zur Rücksetzung erhalten. Bewusst ausgewählte Testdaten sollen wiederverwendbar bleiben. Produktivdaten und Schlüssel bleiben ausgeschlossen. Die Rücksetzung eines privaten Arbeitsbereichs darf keine gemeinsam genutzte Stufe löschen. Gäste erhalten ausgewählte Dienste, optional lesenden Testdatenbankzugriff. Nur geprüfte Testdaten aus der Versionsverwaltung überstehen den Reset.

**C · Freigabeweg.** Dev Testing → Dev Alpha → Dev Beta → Dev Release → Testing (Testing) → Testing Alpha → Testing Beta → Testing Release → Production Canary → menschliche Freigabe → Production Release. Pro Freigabe wechselt genau ein Dienst die Stufe, auch wenn mehrere lokal laufen. Die Produktionsfreigabe erfordert einen Release Manager mit einer anderen Konto-ID als der Uploader. Der erste Upload landet privat. Jede weitere Stufe erfordert die Nachweise der vorherigen Stufe für denselben Paket-Hash. Neue Inhalte beginnen von vorn. Paketdienst und Deployment prüfen die Reihenfolge serverseitig. Tokens sind an Umgebung und Deployment gebunden. Der bestehende Schalter für die Platzierung in Produktion ersetzt diese Freigabekette nicht.

Diese drei Schritte sind ein Entwurf. Die Regeln gelten erst nach Implementierung und Test. Eine Desktop-Sitzung, ein automatischer Datenbank-Reset oder ein Produktions-Rollout wird durch diesen Plan nicht gestartet.

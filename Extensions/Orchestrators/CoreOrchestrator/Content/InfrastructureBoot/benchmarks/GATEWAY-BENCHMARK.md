# Latenz und Überlast am Gateway

[Anleitung für den Pool](../../../../../Services/Infrastructure/NovaLoadBalancerService/README.md) · [Testprogramm](../../../../../Services/Infrastructure/NovaLoadBalancerService/Tests/test_ingress.py)

## Lokaler Vergleich

Für jede Anfrage öffnet der Python-Client eine neue TLS-1.3-Verbindung zum Rust-Eingang. Zwei lokale HTTPS-Testdienste verzögern ihre Antwort auf `/measure` um 120 ms am Primary und 3 ms an der Replika. Beide haben dasselbe Gewicht. Das Limit von nur einem laufenden Auftrag je Ziel ist absichtlich niedrig, um die Ablehnung bei Überlast zu prüfen. Jede serielle Messung folgt auf fünf Aufwärmanfragen. Die Perzentile beziehen sich nur auf erfolgreiche Antworten und verwenden den nächsthöheren Rang.

| Ein Laborlauf | Anfragen | HTTP 200 | davon Replika | HTTP 503 | p50 | p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Nur Primary freigegeben | 20 | 20 | 0 | 0 | 124,48 ms | 130,23 ms |
| Beide freigegeben | 64 | 64 | 62 | 0 | 6,48 ms | 14,58 ms |
| Beide, vier gleichzeitige Clients | 32 | 13 | 12 | 19 | 8,85 ms | 126,26 ms |

Ein zweiter Lauf nach der Trennung der Auswahlzähler je Gruppe ergab 125,76 ms und 9,74 ms im Median sowie 135,09 ms und 14,44 ms am 95. Perzentil. In diesem Lauf wurden bei vier Clients 17 von 32 Anfragen abgewiesen.

In beiden Läufen übernahm die Replika 62 von 64 seriellen Anfragen. Der Eingang prüfte weiter stichprobenartig das langsamere Ziel. Bei vier gleichzeitigen Clients und zwei Plätzen wurden im ersten Lauf 19 Anfragen abgewiesen. Das ist der Preis des hier gewählten Überlastschutzes. Die Dienstverzögerungen sind künstlich. Diese Messung enthält weder eine Fernverbindung noch eine Tokenprüfung und sagt nichts über die Produktionskapazität aus.

## Wiederholen

Den [Linux-Test](../../../../../Services/Infrastructure/NovaLoadBalancerService/README.md#linux-test-im-repository) mit der zusätzlichen Umgebungsvariable `NOVA_INGRESS_BENCH=1` ausführen. Die Messung läuft im lokalen Testprozess ohne externe Dienste. Die abschließende Prüfung mit zwei nativen Gateways läuft separat, wenn das dritte Argument angegeben ist.

Für die Abnahme zwei Standorte mit ihren tatsächlichen Latenzen verwenden. Einmal mit und einmal ohne Token messen, den Verifier separat beobachten, danach jeweils eine Replika entziehen und wieder zuschalten. Fehlerquote, belegte Plätze, p50, p95 und p99 je Standort und Revision protokollieren. Erst nach dieser Messung die Limits und die Zahl der Replikas festlegen.

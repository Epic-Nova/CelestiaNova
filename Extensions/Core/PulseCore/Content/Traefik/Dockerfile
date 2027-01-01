# Build with only the files in the exported PulseCore bundle.
FROM ubuntu:24.04 AS build
RUN apt-get update && apt-get install -y --no-install-recommends g++ libcurl4-openssl-dev
WORKDIR /work
COPY *.h *.cpp *.hpp ./
RUN g++ -std=c++17 -O2 -pthread -I. collector.cpp TraefikTelemetry.cpp TelemetryStore.cpp -lcurl -o /pulse

FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends libcurl4t64 && rm -rf /var/lib/apt/lists/*
COPY --from=build /pulse /usr/local/bin/pulse-traefik
USER 10001:10001
WORKDIR /out
ENTRYPOINT ["/usr/local/bin/pulse-traefik"]

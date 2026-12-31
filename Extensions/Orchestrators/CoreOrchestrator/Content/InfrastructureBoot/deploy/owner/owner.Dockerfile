FROM rust:1.94-bookworm AS celestia_release
RUN apt-get update && apt-get install -y --no-install-recommends cmake ninja-build rsync pkg-config libssl-dev libsqlite3-dev libcurl4-openssl-dev python3 git ca-certificates
WORKDIR /src
COPY . .
ENV CELESTIA_BUILD_JOBS=2 CARGO_BUILD_JOBS=2 CMAKE_GENERATOR=Ninja
RUN mkdir /work && bash Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/build-native-role.sh owner /work /release

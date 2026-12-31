FROM rust:1.94-bookworm@sha256:6ae102bdbf528294bc79ad6e1fae682f6f7c2a6e6621506ba959f9685b308a55 AS celestia_release
RUN apt-get update && apt-get install -y --no-install-recommends cmake ninja-build rsync pkg-config libssl-dev libsqlite3-dev libcurl4-openssl-dev python3 git ca-certificates
WORKDIR /src
COPY . .
ENV CELESTIA_BUILD_JOBS=2 CARGO_BUILD_JOBS=2 CMAKE_GENERATOR=Ninja
RUN mkdir /work && bash Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/build-native-role.sh owner /work /release

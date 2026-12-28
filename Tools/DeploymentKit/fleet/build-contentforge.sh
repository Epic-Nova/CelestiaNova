#!/bin/sh
set -eu
cd "$(dirname "$0")/../../.."
source_dir=Extensions/Core/ContentForge/Source
output="${1:-Tools/DeploymentKit/fleet/contentforge-bootstrap}"
c++ -O2 -std=c++17 -I Source/Public -I "$source_dir" \
    Tools/DeploymentKit/fleet/ContentForgeBootstrap.cpp "$source_dir/ArtifactRegistry.cpp" \
    -lcrypto -o "$output"

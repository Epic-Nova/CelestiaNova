#pragma once

#include "ExtensionSpecific/IVerifiedArtifactTransport.h"

namespace NovaArtifactTransport {

Core::VerifiedArtifactResult Download(const Core::VerifiedArtifactRequest& request,
                                      const Core::IVerifiedArtifactTransport::Receiver& receiver);

} // namespace NovaArtifactTransport

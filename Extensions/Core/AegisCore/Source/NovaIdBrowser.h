#pragma once

#include <string>

namespace AegisNativeLogin {

// The caller supplies a Nova ID approval URL already verified against the
// configured Portal origin. Only the bare approval URL is sent to the system
// URL handler.
bool OpenBrowser(const std::string& approvedUrl);

} // namespace AegisNativeLogin

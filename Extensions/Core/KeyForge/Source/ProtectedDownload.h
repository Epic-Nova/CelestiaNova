#pragma once
#ifndef _WIN32
#include <string>
#include <functional>
namespace KeyForge {
// Local trusted adapter. The caller must bind the session to the authenticated
// request, never to a user-supplied dashboard parameter.
using DownloadKeyReader = std::function<std::string(const std::string&)>;
std::string ProtectedDownload(bool prepare, const std::string& request, const DownloadKeyReader& readKey);
}
#endif

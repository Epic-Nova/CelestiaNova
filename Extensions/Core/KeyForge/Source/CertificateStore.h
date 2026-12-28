#pragma once

#ifndef _WIN32
#include "CertificateProvider.h"
#include <functional>
#include <string>

namespace KeyForge {
using CaPassword = std::function<std::string()>;

CertificateFiles ResolveCertificate(const std::string& scope, const std::string& hostname, const CaPassword& password);
std::string CertificateCommand(const std::string& flag, const std::string& value, const CaPassword& password);
} // namespace KeyForge
#endif

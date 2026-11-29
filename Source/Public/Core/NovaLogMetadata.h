#pragma once

#include "Core/ModuleAPI.h"

namespace Core {
enum class LogType
{
    Log,
    Debug,
    Warning,
    Error,
    FatalError,
    Assert
};

// Carries severity only. Raw messages never enter the subscriber API.
class NOVA_CORE_API NovaLogMetadata
{
public:
    using Observer = void (*)(void* context, LogType severity);

    // A single in-process observer may attach. The observer runs synchronously
    // and must not log, call back into this API, or perform I/O.
    static bool Attach(void* context, Observer observer);

    // Waits for any in-flight observer call before returning.
    static void Detach(void* context);

private:
    friend class NovaLog;
    static void Publish(LogType severity);
};
} // namespace Core

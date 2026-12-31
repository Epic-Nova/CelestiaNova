#include "../Source/CanvasCore.h"
#include <stdexcept>
#include <iostream>

static void Check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

int main() {
    CanvasCoreModule module;
    Core::CanvasToastNotification toast;
    using Severity = Core::CanvasNotificationSeverity;
    toast.TargetMenuId = "dns";
    toast.Severity = Severity::Info;
    toast.Title = "first";
    module.PublishCanvasToast(toast);
    toast.Title = "second";
    module.PublishCanvasToast(toast);
    toast.Severity = Severity::Warning;
    toast.Title = "warning";
    module.PublishCanvasToast(toast);
    toast.Severity = Severity::Critical;
    toast.Title = "critical";
    module.PublishCanvasToast(toast);
    toast.Severity = Severity::Error;
    toast.Title = "error";
    module.PublishCanvasToast(toast);
    Check(module.ConsumeCanvasToastsForMenu("test::mail", 7).empty(), "Toast leaked across menus");
    const auto severe = module.ConsumeCanvasToastsForMenu("network::dns", 2);
    Check(severe.size() == 2 && severe[0].Title == "critical" && severe[0].bRequireAcknowledge &&
          severe[1].Title == "error", "Alert priority or acknowledgement lost");
    const auto rest = module.ConsumeCanvasToasts(0);
    Check(rest.size() == 3 && rest[0].Title == "warning" && rest[1].Title == "first" &&
          rest[2].Title == "second", "Equal priority alerts lost insertion order");
    toast.bRequireAcknowledge = true;
    toast.Title = "ack";
    module.PublishCanvasToast(toast);
    toast.bRequireAcknowledge = false;
    toast.Title = "pressure";
    toast.Severity = Severity::Info;
    for (int i = 0; i < 200; ++i) module.PublishCanvasToast(toast);
    const auto pressure = module.ConsumeCanvasToasts(0);
    Check(pressure.size() == 64 && pressure.front().Title == "ack", "Alert lost under pressure");
    std::cout << "Shell notifications: order, priority, critical acknowledgement, filtering and queue pressure passed\n";
}

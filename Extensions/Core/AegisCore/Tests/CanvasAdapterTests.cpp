#include "DashboardCanvas.h"
#include <stdexcept>

using namespace AegisDashboard;

namespace {
void Check(bool valid) {
    if (!valid) throw std::runtime_error("Canvas authorization check failed");
}

struct Session final : Core::IAegisOperatorSession {
    std::uint64_t current = 0;
    std::uint64_t OperatorSessionGeneration() const override { return current; }
    bool AuthorizeOperatorRequest(const std::string&, Core::SecureHttpsRequest&, std::uint64_t&) const override {
        throw std::runtime_error("The display adapter must not request credentials");
    }
};

Session session;
int displays = 0;
enum class Event { Valid, ExpireOnTick, ReplaceOnReturn } event;
}

// The terminal is an untrusted source of input. Even if it ignores an
// expiry notification and returns a submit event, the adapter must refuse it.
Json Core::RunCanvas(const Json& page, CanvasTick tick) {
    ++displays;
    Check(page.at("kind") == "form" && page.at("items").size() == 2);
    if (event == Event::ExpireOnTick) session.current = 0;
    const auto patch = tick(Json::object());
    if (event == Event::ExpireOnTick) Check(patch.at("exit") == "expired");
    else Check(patch.at("notice") == "OK");
    if (event == Event::ReplaceOnReturn) ++session.current;
    return {{"id", "confirm"}, {"values", {{"target", "App (3)"}}}};
}

int main() {
    std::vector<std::string> options{"App", "App (2)", "App", "App"};
    Canvas::Unique(options);
    Check(options == std::vector<std::string>{"App", "App (2)", "App (3)", "App (4)"});
    auto page = Canvas::Form("Network", "Demo", "", true);
    Canvas::Select(page, "target", "Target", options, 0, true);
    Canvas::Action(page, "confirm", "Confirm change");
    int updates = 0;
    const auto view = [&] {
        return Canvas::Guarded(session, 7, page, [&](const Json&) -> Json {
            ++updates;
            return {{"notice", "OK"}};
        });
    };
    Check(view().at("id") == "expired");
    session.current = 8;
    Check(view().at("id") == "expired");
    Check(displays == 0 && updates == 0);
    session.current = 7;
    event = Event::ExpireOnTick;
    Check(view().at("id") == "expired");
    Check(displays == 1 && updates == 0);
    session.current = 7;
    event = Event::ReplaceOnReturn;
    Check(view().at("id") == "expired");
    Check(displays == 2 && updates == 1);
    session.current = 7;
    event = Event::Valid;
    const auto reply = view();
    Check(displays == 3 && updates == 2 && reply.at("id") == "confirm");
    Check(Canvas::Choice(reply, "target", options, 0) == 2);
    Check(Canvas::Choice(reply, "absent", options, 1) == 1);
}

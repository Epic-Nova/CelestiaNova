#include "Utils/CanvasTerminal.h"
#include <memory>
#include <stdexcept>

extern "C" {
using CanvasCallback = const char* (*)(void*, const char*);
char* nova_canvas_run(const char*, void*, CanvasCallback);
void nova_canvas_free(char*);
}

namespace {
using Json = nlohmann::json;
struct Context {
    const Core::CanvasTick& fn;
    std::string reply;
    std::exception_ptr error;
};

const char* tick(void* data, const char* event) noexcept {
    auto& context = *static_cast<Context*>(data);
    try {
        context.reply = context.fn(Json::parse(event)).dump(-1, ' ', false, Json::error_handler_t::replace);
        return context.reply.c_str();
    } catch (...) {
        context.error = std::current_exception();
        return nullptr;
    }
}
}

namespace Core {
static thread_local bool german = false;
void SetCanvasGerman(bool enabled) { german = enabled; }
bool CanvasGerman() { return german; }

Json RunCanvas(const Json& model, CanvasTick onTick) {
    Context context{onTick, {}, {}};
    const auto request = model.dump(-1, ' ', false, Json::error_handler_t::replace);
    std::unique_ptr<char, decltype(&nova_canvas_free)> result(
        nova_canvas_run(request.c_str(), &context, onTick ? tick : nullptr), nova_canvas_free);
    if (context.error) std::rethrow_exception(context.error);
    if (!result) throw std::runtime_error("Canvas could not open the terminal. Use an interactive terminal or CLI mode.");
    return Json::parse(result.get());
}
}

#pragma once

#include <chrono>
#include <condition_variable>
#include <mutex>
#include <thread>
#include <algorithm>
#include <utility>
#include <vector>
#include <ftxui/component/component.hpp>
#include <ftxui/component/screen_interactive.hpp>
#include <ftxui/dom/elements.hpp>
#include <ftxui/screen/terminal.hpp>

namespace Utils::ConsoleStyle {
// Novaverse dark studio tokens. Keep a second, non-colour focus cue on
// terminals that reduce RGB to a small palette.
inline const auto Ink = ftxui::Color::RGB(18, 12, 27);
inline const auto Surface = ftxui::Color::RGB(29, 20, 41);
inline const auto Raised = ftxui::Color::RGB(40, 27, 54);
inline const auto Rule = ftxui::Color::RGB(100, 73, 123);
inline const auto Ice = ftxui::Color::RGB(250, 247, 255);
inline const auto Muted = ftxui::Color::RGB(201, 193, 215);
inline const auto Accent = ftxui::Color::RGB(223, 186, 255);
inline const auto Brand = ftxui::Color::RGB(189, 118, 244);
inline const auto Focus = ftxui::Color::RGB(245, 203, 255);
inline const auto Notice = ftxui::Color::RGB(255, 202, 125);
inline const auto Failure = ftxui::Color::RGB(255, 148, 170);
inline const auto Success = ftxui::Color::RGB(126, 224, 194);

// Only views with live data need a timer. Wake the worker immediately when
// leaving a screen so rapid menu hops do not each incur a polling delay.
class Repaint {
    std::mutex mutex_;
    std::condition_variable wake_;
    bool stop_ = false;
    std::thread worker_;
public:
    explicit Repaint(ftxui::ScreenInteractive& screen) : worker_([this, &screen] {
        std::unique_lock lock(mutex_);
        while (!wake_.wait_for(lock, std::chrono::milliseconds(250), [this] { return stop_; }))
            screen.PostEvent(ftxui::Event::Custom);
    }) {}
    ~Repaint() {
        {
            std::lock_guard lock(mutex_);
            stop_ = true;
        }
        wake_.notify_one();
        worker_.join();
    }
};

inline ftxui::Element Header(const std::string& title, const std::string& mode) {
    using namespace ftxui;
    const int width = Terminal::Size().dimx;
    Elements row{text("  ✦  ") | color(Brand)};
    if (width > 57) {
        row.push_back(text("Celestia Nova") | ftxui::bold | color(Ice));
        row.push_back(text("   /   ") | color(Rule));
    }
    row.push_back(text(title) | color(Accent) | ftxui::bold | xflex);
    if (width > 45) row.push_back(text("  " + mode + "  ") | color(Muted));
    return hbox(std::move(row)) | bgcolor(Surface);
}

inline ftxui::ButtonOption Action(bool danger = false) {
    using namespace ftxui;
    auto options = ButtonOption::Simple();
    options.transform = [danger](const EntryState& entry) {
        const bool compact = Terminal::Size().dimx < 74;
        const std::string prefix = compact ? (entry.focused ? "›" : " ") : (entry.focused ? " › " : "   ");
        auto label = text(prefix + entry.label + (compact ? " " : "  "));
        if (entry.focused)
            return label | ftxui::bold | color(Ink) | bgcolor(danger ? Failure : Focus);
        return label | color(danger ? Failure : Ice) | bgcolor(entry.active ? Raised : Surface);
    };
    return options;
}

// Keep a single interactive screen. A full-screen sheet owns input until
// dismissed, so closing it cannot also submit the form behind it.
class InfoSheet {
    std::string title_;
    std::vector<std::pair<std::string,std::string>> sections_;
    int current_ = 0;
    ftxui::Box close_{};
public:
    bool Visible() const { return !sections_.empty(); }
    void Show(std::string title, std::vector<std::pair<std::string,std::string>> sections) {
        title_ = std::move(title);
        sections_ = std::move(sections);
        current_ = 0;
    }
    bool Handle(ftxui::Event event) {
        using namespace ftxui;
        if (!Visible()) return false;
        if (event == Event::Escape || event == Event::Return || event == Event::F1 ||
            (event.is_mouse() && event.mouse().motion == Mouse::Pressed && event.mouse().button == Mouse::Left &&
             close_.Contain(event.mouse().x, event.mouse().y))) {
            sections_.clear();
            return true;
        }
        if (event == Event::ArrowDown || event == Event::Tab || event == Event::PageDown ||
            (event.is_mouse() && event.mouse().button == Mouse::WheelDown)) ++current_;
        if (event == Event::ArrowUp || event == Event::TabReverse || event == Event::PageUp ||
            (event.is_mouse() && event.mouse().button == Mouse::WheelUp)) --current_;
        current_ = std::clamp(current_, 0, static_cast<int>(sections_.size()) - 1);
        return true;
    }
    ftxui::Element Render() {
        using namespace ftxui;
        Elements rows;
        for (int i = 0; i < static_cast<int>(sections_.size()); ++i) {
            const auto& item = sections_[i];
            auto section = vbox({text(""), text(item.first) | color(i == current_ ? Focus : Accent) | ftxui::bold,
                                 paragraph(item.second) | color(Muted), text("")});
            if (i == current_) section = section | focus;
            rows.push_back(section);
        }
        return vbox({Header(title_, "Info"), separatorLight() | color(Rule),
            hbox({text("   "), vbox(std::move(rows)) | vscroll_indicator | yframe | flex, text("   ")}) | flex,
            hbox({text("  Esc  Close  ") | ftxui::bold | color(Ink) | bgcolor(Focus) | reflect(close_),
                  text("   ↑↓ Sections") | color(Muted), filler()}) | bgcolor(Surface)})
            | color(Ice) | bgcolor(Ink) | flex;
    }
};
} // namespace Utils::ConsoleStyle

# A single copy of the terminal runtime for all clients of Core::RunCanvas.
# This includes the progress viewer which runs before extensions are loaded.
find_program(CANVAS_CARGO cargo HINTS "$ENV{HOME}/.cargo/bin" REQUIRED)
set(_canvas_root "${CMAKE_CURRENT_LIST_DIR}")
set(_canvas_build "${CMAKE_BINARY_DIR}/cargo-canvas")
set(_canvas_lib "${_canvas_build}/release/${CMAKE_STATIC_LIBRARY_PREFIX}nova_canvas${CMAKE_STATIC_LIBRARY_SUFFIX}")
file(GLOB_RECURSE _canvas_sources CONFIGURE_DEPENDS "${_canvas_root}/src/*.rs")
add_custom_command(
    OUTPUT "${_canvas_lib}"
    COMMAND "${CANVAS_CARGO}" build --lib --release --locked --target-dir "${_canvas_build}"
    WORKING_DIRECTORY "${_canvas_root}"
    DEPENDS ${_canvas_sources} "${_canvas_root}/Cargo.toml" "${_canvas_root}/Cargo.lock"
    COMMENT "Building CanvasCore · Rust / Ratatui"
    VERBATIM)
add_custom_target(NovaCanvasBuild DEPENDS "${_canvas_lib}")
add_library(NovaCanvasTerminal STATIC IMPORTED GLOBAL)
set_target_properties(NovaCanvasTerminal PROPERTIES IMPORTED_LOCATION "${_canvas_lib}")
add_dependencies(NovaCanvasTerminal NovaCanvasBuild)
target_link_libraries(NovaCore PRIVATE NovaCanvasTerminal)
if(WIN32)
    target_link_libraries(NovaCore PRIVATE ws2_32 userenv bcrypt advapi32 ntdll)
elseif(APPLE)
    target_link_libraries(NovaCore PRIVATE "-framework Security" "-framework CoreFoundation" iconv)
else()
    find_package(Threads REQUIRED)
    target_link_libraries(NovaCore PRIVATE Threads::Threads ${CMAKE_DL_LIBS})
endif()

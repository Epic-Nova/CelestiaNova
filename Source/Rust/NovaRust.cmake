# Link the Rust part of a native Celestia service. Keep Cargo builds outside Source/
# so the extension generator never collects build-script outputs or test sources.
function(nova_rust_service target crate lib)
    find_program(NOVA_RUST_CARGO cargo)
    set(default_rust OFF)
    if(NOVA_RUST_CARGO)
        set(default_rust ON)
    endif()
    option(NOVA_RUST_SERVICES "Build Rust service extensions" ${default_rust})
    if(NOVA_RUST_SERVICES AND NOT NOVA_RUST_CARGO)
        message(FATAL_ERROR "NOVA_RUST_SERVICES requires cargo on PATH")
    endif()
    if(NOT NOVA_RUST_SERVICES)
        message(STATUS "${target}: Rust runtime disabled, configuration will be refused")
        return()
    endif()
    set(root "${CMAKE_CURRENT_FUNCTION_LIST_DIR}")
    set(NOVA_RUST_TARGET_DIR "${CMAKE_BINARY_DIR}/nova-rust" CACHE PATH "Cargo output for Rust service extensions")
    set(archive "${NOVA_RUST_TARGET_DIR}/release/${CMAKE_STATIC_LIBRARY_PREFIX}${lib}${CMAKE_STATIC_LIBRARY_SUFFIX}")
    file(GLOB_RECURSE inputs CONFIGURE_DEPENDS "${crate}/src/*.rs" "${root}/celestia-sdk/src/*.rs"
        "${root}/ValveCluster/src/*" "${root}/ValveCluster/Cargo.toml"
        "${root}/GatewayPages/src/*" "${root}/GatewayPages/Cargo.toml"
        "${root}/Admission/src/*.rs" "${root}/Admission/Cargo.toml")
    add_custom_command(OUTPUT "${archive}"
        COMMAND "${NOVA_RUST_CARGO}" build --lib --release --locked --offline --manifest-path "${crate}/Cargo.toml"
                --target-dir "${NOVA_RUST_TARGET_DIR}"
        DEPENDS ${inputs} "${crate}/Cargo.toml" "${crate}/Cargo.lock" "${root}/celestia-sdk/Cargo.toml"
        VERBATIM)
    add_custom_target(${target}_cargo DEPENDS "${archive}")
    add_dependencies(${target} ${target}_cargo)
    target_include_directories(${target} PRIVATE "${root}")
    target_compile_definitions(${target} PRIVATE NOVA_RUST_SERVICE=1)
    target_link_libraries(${target} PRIVATE "${archive}" ${CMAKE_DL_LIBS})
    if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
        target_link_options(${target} PRIVATE "-Wl,--exclude-libs,lib${lib}.a")
    elseif(WIN32)
        target_link_libraries(${target} PRIVATE ws2_32 bcrypt ntdll userenv advapi32)
    endif()
endfunction()

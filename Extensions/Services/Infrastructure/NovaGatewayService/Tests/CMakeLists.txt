cmake_minimum_required(VERSION 3.20)
project(GatewayProtocolTests LANGUAGES CXX)

enable_testing()
find_package(OpenSSL 3.0 REQUIRED)
find_package(Threads REQUIRED)

add_executable(GatewayProtocolTests
    GatewayProtocolTests.cpp
    ../Source/GatewayProtocol.cpp
    ../Source/GatewayStateStore.cpp
)
target_compile_features(GatewayProtocolTests PRIVATE cxx_std_17)
target_include_directories(GatewayProtocolTests PRIVATE ../Source ../../../../../Source/ThirdParty)
target_link_libraries(GatewayProtocolTests PRIVATE OpenSSL::Crypto Threads::Threads)
if(WIN32)
    target_compile_definitions(GatewayProtocolTests PRIVATE NOMINMAX)
endif()
add_test(NAME GatewayProtocolTests COMMAND GatewayProtocolTests)

if(UNIX)
    find_package(Python3 COMPONENTS Interpreter QUIET)
    find_program(OPENSSL_PROGRAM openssl)
    if(Python3_Interpreter_FOUND AND OPENSSL_PROGRAM)
        add_executable(WorkloadGatewayHttpTestHost
            WorkloadGatewayHttpTestHost.cpp
            ../Source/GatewayProtocol.cpp
            ../Source/GatewayStateStore.cpp
            ../Source/WorkloadGatewayRuntime.cpp
            ../Source/ProviderRouting.cpp
            ../Source/PublishedAuthRoute.cpp
        )
        target_compile_features(WorkloadGatewayHttpTestHost PRIVATE cxx_std_17)
        target_compile_definitions(WorkloadGatewayHttpTestHost PRIVATE CPPHTTPLIB_OPENSSL_SUPPORT)
        target_include_directories(WorkloadGatewayHttpTestHost PRIVATE
            ../../../../Core/KeyForge/Source ../Source ../../../../../Source/Public ../../../../../Source/ThirdParty ../../../../../Source/ServiceThirdParty
        )
        target_link_libraries(WorkloadGatewayHttpTestHost PRIVATE OpenSSL::SSL OpenSSL::Crypto Threads::Threads)
        add_test(NAME WorkloadGatewayHttpTests
            COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/WorkloadGatewayHttpTests.py"
                    $<TARGET_FILE:WorkloadGatewayHttpTestHost> "${OPENSSL_PROGRAM}"
                    "${CMAKE_CURRENT_SOURCE_DIR}/../NovaGatewayService.json"
        )
        set_tests_properties(WorkloadGatewayHttpTests PROPERTIES TIMEOUT 45)
        add_test(NAME GatewayTlsTests
            COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/GatewayTlsTests.py"
                    $<TARGET_FILE:WorkloadGatewayHttpTestHost> "${OPENSSL_PROGRAM}"
        )
        set_tests_properties(GatewayTlsTests PROPERTIES TIMEOUT 25)
    endif()
endif()

if(TARGET WorkloadGatewayHttpTestHost)
    include("${CMAKE_CURRENT_LIST_DIR}/../Source/Rust/Scheduler.cmake")
    nova_link_gateway_scheduler(WorkloadGatewayHttpTestHost)
    if(NOVA_GATEWAY_RUST)
        add_test(NAME GatewayRustSchedulerTests COMMAND "${NOVA_GATEWAY_CARGO}" test --release --offline --locked
                 --manifest-path "${CMAKE_CURRENT_LIST_DIR}/../Source/Rust/Cargo.toml"
                 --target-dir "${NOVA_GATEWAY_CARGO_TARGET_DIR}")
    endif()
endif()

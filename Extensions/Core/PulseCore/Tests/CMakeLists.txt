cmake_minimum_required(VERSION 3.20)
project(PulseCoreTests LANGUAGES CXX)

enable_testing()
find_package(Threads REQUIRED)

add_executable(PulseCoreTests TelemetryStoreTests.cpp ../Source/HostTelemetry.cpp ../Source/TelemetryStore.cpp)
target_compile_features(PulseCoreTests PRIVATE cxx_std_17)
target_include_directories(PulseCoreTests PRIVATE ../Source ../../../../Source/ThirdParty)
target_link_libraries(PulseCoreTests PRIVATE Threads::Threads)
if(WIN32)
    target_link_libraries(PulseCoreTests PRIVATE Iphlpapi)
endif()

add_test(NAME PulseCoreTests COMMAND PulseCoreTests "${CMAKE_CURRENT_BINARY_DIR}")

add_executable(TraefikTelemetryTests TraefikTelemetryTests.cpp ../Source/TraefikTelemetry.cpp ../Source/TelemetryStore.cpp)
target_compile_features(TraefikTelemetryTests PRIVATE cxx_std_17)
target_include_directories(TraefikTelemetryTests PRIVATE ../Source ../../../../Source/ThirdParty)
target_link_libraries(TraefikTelemetryTests PRIVATE Threads::Threads)
add_test(NAME TraefikTelemetryTests COMMAND TraefikTelemetryTests)

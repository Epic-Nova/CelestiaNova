cmake_minimum_required(VERSION 3.20)
project(ValveCoreTests LANGUAGES CXX)

enable_testing()
find_package(Threads REQUIRED)

add_executable(ValveCoreTests RateLimiterTests.cpp ../Source/RateLimiter.cpp)
target_compile_features(ValveCoreTests PRIVATE cxx_std_17)
target_include_directories(ValveCoreTests PRIVATE
    ../Source
    ../../../../Source/Public
    ../../../../Source/ThirdParty
)
target_link_libraries(ValveCoreTests PRIVATE Threads::Threads)
add_test(NAME ValveCoreTests COMMAND ValveCoreTests "${CMAKE_CURRENT_SOURCE_DIR}/../ValveCore.json")

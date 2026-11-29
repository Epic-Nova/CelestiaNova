cmake_minimum_required(VERSION 3.15)
project(AegisDashboardTests LANGUAGES CXX)

enable_testing()
add_executable(AegisDashboardTests NetworkDashboardTests.cpp ../Source/NetworkDashboard.cpp)
target_compile_features(AegisDashboardTests PRIVATE cxx_std_17)
target_include_directories(AegisDashboardTests PRIVATE
    ../Source ../../../../Source/Public ../../../../Source/ThirdParty)
add_test(NAME AegisDashboard COMMAND AegisDashboardTests)

cmake_minimum_required(VERSION 3.15)
project(MariaDBOrchestratorTests LANGUAGES CXX)

enable_testing()
add_executable(MariaDBPlanTests MariaDBPlanTests.cpp ../Source/MariaDBPlan.cpp)
target_include_directories(MariaDBPlanTests PRIVATE ../Source)
target_compile_features(MariaDBPlanTests PRIVATE cxx_std_17)
add_test(NAME MariaDBPlan COMMAND MariaDBPlanTests)

cmake_minimum_required(VERSION 3.15)
project(AegisDashboardTests LANGUAGES CXX)

enable_testing()
add_executable(AegisDashboardTests NetworkDashboardTests.cpp ../Source/NetworkDashboard.cpp)
target_compile_features(AegisDashboardTests PRIVATE cxx_std_17)
target_include_directories(AegisDashboardTests PRIVATE
    ../Source ../../../../Source/Public ../../../../Source/ThirdParty)
add_test(NAME AegisDashboard COMMAND AegisDashboardTests)

find_package(OpenSSL 3 REQUIRED COMPONENTS Crypto)
add_executable(AegisInfrastructureTests InfrastructureTests.cpp ../Source/NetworkDashboard.cpp
    ../Source/InfrastructureDashboard.cpp ../Source/DashboardArtifact.cpp)
target_compile_features(AegisInfrastructureTests PRIVATE cxx_std_17)
target_include_directories(AegisInfrastructureTests PRIVATE
    ../Source ../../../../Source/Public ../../../../Source/ThirdParty)
target_link_libraries(AegisInfrastructureTests PRIVATE OpenSSL::Crypto)
if(WIN32)
    target_link_libraries(AegisInfrastructureTests PRIVATE Advapi32)
endif()
add_test(NAME AegisInfrastructure COMMAND AegisInfrastructureTests)

add_executable(AegisCanvasAdapterTests CanvasAdapterTests.cpp)
target_compile_features(AegisCanvasAdapterTests PRIVATE cxx_std_17)
target_compile_definitions(AegisCanvasAdapterTests PRIVATE NOVA_STATIC)
target_include_directories(AegisCanvasAdapterTests PRIVATE
    ../Source ../../../../Source/Public ../../../../Source/ThirdParty)
add_test(NAME AegisCanvasAdapter COMMAND AegisCanvasAdapterTests)

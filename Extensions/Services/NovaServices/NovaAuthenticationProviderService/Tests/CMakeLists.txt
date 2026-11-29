cmake_minimum_required(VERSION 3.20)
project(NovaAuthenticationProviderServiceTests LANGUAGES CXX)

find_package(OpenSSL 3.0 REQUIRED)
find_package(Threads REQUIRED)
find_package(Python3 COMPONENTS Interpreter REQUIRED)
find_program(OPENSSL_PROGRAM openssl REQUIRED)
enable_testing()

add_executable(ProviderPlacementTestHost ProviderPlacementTestHost.cpp ../Source/ProviderPlacement.cpp)
target_compile_features(ProviderPlacementTestHost PRIVATE cxx_std_17)
target_compile_definitions(ProviderPlacementTestHost PRIVATE CPPHTTPLIB_OPENSSL_SUPPORT)
target_include_directories(ProviderPlacementTestHost PRIVATE
    ../Source ../../../../../Source/ThirdParty ../../../../../Source/ServiceThirdParty
)
target_link_libraries(ProviderPlacementTestHost PRIVATE OpenSSL::SSL OpenSSL::Crypto Threads::Threads)
add_test(NAME ProviderPlacementHttpTests COMMAND "${Python3_EXECUTABLE}"
    "${CMAKE_CURRENT_SOURCE_DIR}/ProviderPlacementHttpTests.py" $<TARGET_FILE:ProviderPlacementTestHost> "${OPENSSL_PROGRAM}")
set_tests_properties(ProviderPlacementHttpTests PROPERTIES TIMEOUT 50)

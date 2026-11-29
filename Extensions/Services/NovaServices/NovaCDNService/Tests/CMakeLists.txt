cmake_minimum_required(VERSION 3.20)
project(NovaCDNServiceTests LANGUAGES CXX)

find_package(OpenSSL 3.0 REQUIRED)
enable_testing()

add_executable(RegistryArtifactTests RegistryArtifactTests.cpp ../Source/RegistryArtifacts.cpp)
target_compile_features(RegistryArtifactTests PRIVATE cxx_std_17)
target_include_directories(RegistryArtifactTests PRIVATE ../Source ../../../../../Source/ThirdParty)
target_link_libraries(RegistryArtifactTests PRIVATE OpenSSL::Crypto)
add_test(NAME RegistryArtifactTests COMMAND RegistryArtifactTests)

if(UNIX)
    find_package(Python3 COMPONENTS Interpreter QUIET)
    find_program(OPENSSL_PROGRAM openssl)
    if(Python3_Interpreter_FOUND AND OPENSSL_PROGRAM)
        find_package(Threads REQUIRED)
        add_executable(CdnHttpTestHost
            CdnHttpTestHost.cpp ../Source/CdnRuntime.cpp ../Source/CdnIndex.cpp ../Source/CdnMetadata.cpp ../Source/RegistryArtifacts.cpp
        )
        target_compile_features(CdnHttpTestHost PRIVATE cxx_std_17)
        target_compile_definitions(CdnHttpTestHost PRIVATE CPPHTTPLIB_OPENSSL_SUPPORT)
        target_include_directories(CdnHttpTestHost PRIVATE
            ../Source ../../../../../Source/Public ../../../../../Source/ThirdParty ../../../../../Source/ServiceThirdParty
        )
        target_link_libraries(CdnHttpTestHost PRIVATE OpenSSL::SSL OpenSSL::Crypto Threads::Threads)
        if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
            find_package(SQLite3 3.31 REQUIRED)
            target_link_libraries(CdnHttpTestHost PRIVATE SQLite::SQLite3)
        endif()
        add_test(NAME CdnHttpTests COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/CdnHttpTests.py"
            $<TARGET_FILE:CdnHttpTestHost> "${OPENSSL_PROGRAM}")
        set_tests_properties(CdnHttpTests PROPERTIES TIMEOUT 45)
    endif()
endif()

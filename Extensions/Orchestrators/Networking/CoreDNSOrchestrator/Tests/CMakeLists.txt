cmake_minimum_required(VERSION 3.20)
project(CoreDNSPlanTests LANGUAGES CXX)

enable_testing()
find_package(Python3 REQUIRED COMPONENTS Interpreter)
find_program(COREDNS_BINARY coredns)
find_program(DIG_BINARY dig)

add_executable(CoreDNSPlanTestHost CoreDNSPlanTestHost.cpp ../Source/CoreDNSPlan.cpp)
target_compile_features(CoreDNSPlanTestHost PRIVATE cxx_std_17)
target_include_directories(CoreDNSPlanTestHost PRIVATE ../Source ../../../../../Source/ThirdParty)
if(WIN32)
    target_link_libraries(CoreDNSPlanTestHost PRIVATE Ws2_32)
endif()

add_test(NAME CoreDNSPlanTests COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/CoreDNSPlanTests.py"
    $<TARGET_FILE:CoreDNSPlanTestHost>)
if(UNIX AND COREDNS_BINARY AND DIG_BINARY)
    add_test(NAME CoreDNSReloadTests COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/CoreDNSPlanTests.py"
        $<TARGET_FILE:CoreDNSPlanTestHost> "${COREDNS_BINARY}" "${DIG_BINARY}")
    set_tests_properties(CoreDNSReloadTests PROPERTIES TIMEOUT 30)
endif()

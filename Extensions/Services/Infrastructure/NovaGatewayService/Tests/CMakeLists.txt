cmake_minimum_required(VERSION 3.20)
project(GatewayProtocolTests LANGUAGES NONE)
enable_testing()
find_program(CARGO cargo REQUIRED)
find_package(Python3 REQUIRED COMPONENTS Interpreter)
find_program(OPENSSL_PROGRAM openssl REQUIRED)
set(NOVA_GATEWAY_CARGO_TARGET_DIR "${CMAKE_BINARY_DIR}/rust" CACHE PATH "Gateway test outputs")
set(gateway "${CMAKE_CURRENT_LIST_DIR}/../Source/Rust")
set(host "${NOVA_GATEWAY_CARGO_TARGET_DIR}/release/gateway_test_host${CMAKE_EXECUTABLE_SUFFIX}")
set(options --release --locked --offline --manifest-path "${gateway}/Cargo.toml" --target-dir "${NOVA_GATEWAY_CARGO_TARGET_DIR}")
add_custom_target(WorkloadGatewayHttpTestHost ALL
    COMMAND "${CARGO}" build --bin gateway_test_host ${options} VERBATIM)
add_test(NAME GatewayRustTests COMMAND "${CARGO}" test --lib ${options})
add_test(NAME WorkloadGatewayHttpTests COMMAND "${Python3_EXECUTABLE}" -B
    "${CMAKE_CURRENT_LIST_DIR}/WorkloadGatewayHttpTests.py" "${host}" "${OPENSSL_PROGRAM}"
    "${CMAKE_CURRENT_LIST_DIR}/../NovaGatewayService.json")
add_test(NAME GatewayTlsTests COMMAND "${Python3_EXECUTABLE}" -B
    "${CMAKE_CURRENT_LIST_DIR}/GatewayTlsTests.py" "${host}" "${OPENSSL_PROGRAM}")
set_tests_properties(GatewayTlsTests PROPERTIES ENVIRONMENT "NOVA_TEST_RUST_LISTENER=1")
set_tests_properties(WorkloadGatewayHttpTests GatewayTlsTests PROPERTIES TIMEOUT 90)

option(NOVA_GATEWAY_POSTGRES_TESTS "Run isolated PostgreSQL gateway takeover and TLS tests as a non-root user" OFF)
if(NOVA_GATEWAY_POSTGRES_TESTS)
    add_test(NAME SharedWorkloadTests COMMAND "${Python3_EXECUTABLE}" -B
        "${CMAKE_CURRENT_LIST_DIR}/SharedWorkloadTests.py" "${host}" "${OPENSSL_PROGRAM}"
        "${CMAKE_CURRENT_LIST_DIR}/../NovaGatewayService.json")
    add_test(NAME SharedWorkloadTlsTests COMMAND "${Python3_EXECUTABLE}" -B
        "${CMAKE_CURRENT_LIST_DIR}/SharedWorkloadTests.py" "${host}" "${OPENSSL_PROGRAM}"
        "${CMAKE_CURRENT_LIST_DIR}/../NovaGatewayService.json" --tls-scram)
    set_tests_properties(SharedWorkloadTests SharedWorkloadTlsTests PROPERTIES
        TIMEOUT 120 LABELS "postgres;integration" RESOURCE_LOCK nova_gateway_pg_lab)
endif()

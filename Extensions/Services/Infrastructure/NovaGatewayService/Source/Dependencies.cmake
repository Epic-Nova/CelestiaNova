include("${CMAKE_CURRENT_LIST_DIR}/../../../../../Source/Rust/NovaRust.cmake")
nova_rust_service(${NOVA_PLUGIN_TARGET_NAME} "${CMAKE_CURRENT_LIST_DIR}/Rust" nova_gateway)
if(NOT NOVA_RUST_SERVICES)
    message(FATAL_ERROR "NovaGatewayService requires Cargo and NOVA_RUST_SERVICES=ON")
endif()
target_compile_definitions(${NOVA_PLUGIN_TARGET_NAME} PRIVATE
    NOVA_RUST_MODULE="novagatewayservice" NOVA_RUST_INGRESS NOVA_RUST_CERTIFICATES
    NOVA_RUST_TLS_HOST="GATEWAY_DEFAULT_HOST" NOVA_RUST_TLS_SCOPE="GATEWAY_TLS_SCOPE")

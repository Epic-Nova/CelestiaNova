include("${CMAKE_CURRENT_LIST_DIR}/../../../../../Source/Rust/NovaRust.cmake")
nova_rust_service(${NOVA_PLUGIN_TARGET_NAME} "${CMAKE_CURRENT_LIST_DIR}/Rust" nova_gateway_ingress)

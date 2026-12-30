# Keep cpp-httplib's feature macro and its platform libraries inseparable.
# The OpenSSL backend also uses Apple's trust settings on macOS.
if(NOT TARGET NovaHttpTls)
    find_package(OpenSSL 3 REQUIRED COMPONENTS SSL Crypto)
    add_library(NovaHttpTls INTERFACE)
    target_include_directories(NovaHttpTls INTERFACE "${CMAKE_CURRENT_LIST_DIR}")
    target_compile_definitions(NovaHttpTls INTERFACE CPPHTTPLIB_OPENSSL_SUPPORT)
    target_link_libraries(NovaHttpTls INTERFACE OpenSSL::SSL OpenSSL::Crypto)
    if(APPLE)
        target_link_libraries(NovaHttpTls INTERFACE "-framework Security" "-framework CoreFoundation")
    endif()
endif()

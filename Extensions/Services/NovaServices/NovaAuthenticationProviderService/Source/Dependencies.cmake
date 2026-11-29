find_package(OpenSSL 3.0 REQUIRED)
find_package(Threads REQUIRED)

set(auth_providers_third_party "${CMAKE_CURRENT_LIST_DIR}/../../../../../Source/ServiceThirdParty")
target_include_directories(${NOVA_PLUGIN_TARGET_NAME} PRIVATE "${auth_providers_third_party}")
target_compile_definitions(${NOVA_PLUGIN_TARGET_NAME} PRIVATE CPPHTTPLIB_OPENSSL_SUPPORT)
if(WIN32)
    target_compile_definitions(${NOVA_PLUGIN_TARGET_NAME} PRIVATE _WIN32_WINNT=0x0A00 WINVER=0x0A00)
endif()
target_link_libraries(${NOVA_PLUGIN_TARGET_NAME} PRIVATE OpenSSL::Crypto OpenSSL::SSL Threads::Threads)
install(FILES "${auth_providers_third_party}/httplib.LICENSE"
    DESTINATION share/licenses/celestianova COMPONENT CelestiaRuntime)

find_package(OpenSSL 3 REQUIRED COMPONENTS SSL Crypto)
target_include_directories(${NOVA_PLUGIN_TARGET_NAME} PRIVATE "${CMAKE_CURRENT_LIST_DIR}/../../../../Source/ServiceThirdParty")
target_compile_definitions(${NOVA_PLUGIN_TARGET_NAME} PRIVATE CPPHTTPLIB_OPENSSL_SUPPORT)
if(WIN32)
    target_compile_definitions(${NOVA_PLUGIN_TARGET_NAME} PRIVATE _WIN32_WINNT=0x0A00 WINVER=0x0A00)
endif()
target_link_libraries(${NOVA_PLUGIN_TARGET_NAME} PRIVATE OpenSSL::SSL OpenSSL::Crypto)
install(FILES "${CMAKE_CURRENT_LIST_DIR}/../../../../Source/ServiceThirdParty/httplib.LICENSE"
    DESTINATION share/licenses/celestianova COMPONENT CelestiaRuntime)
if(UNIX)
    install(PROGRAMS "${CMAKE_CURRENT_LIST_DIR}/../Content/request-public-certificate"
        DESTINATION share/celestianova/bin COMPONENT CelestiaRuntime)
endif()

find_package(Threads REQUIRED)

set(auth_providers_third_party "${CMAKE_CURRENT_LIST_DIR}/../../../../../Source/ServiceThirdParty")
include("${auth_providers_third_party}/HttpTls.cmake")
if(WIN32)
    target_compile_definitions(${NOVA_PLUGIN_TARGET_NAME} PRIVATE _WIN32_WINNT=0x0A00 WINVER=0x0A00)
endif()
target_link_libraries(${NOVA_PLUGIN_TARGET_NAME} PRIVATE NovaHttpTls Threads::Threads)
install(FILES "${auth_providers_third_party}/httplib.LICENSE"
    DESTINATION share/licenses/celestianova COMPONENT CelestiaRuntime)

if(NOT WIN32)
    find_package(Threads REQUIRED)
    set(transport_third_party "${CMAKE_CURRENT_LIST_DIR}/../../../../../Source/ServiceThirdParty")
    include("${transport_third_party}/HttpTls.cmake")
    target_link_libraries(${NOVA_PLUGIN_TARGET_NAME} PRIVATE NovaHttpTls Threads::Threads)
    install(FILES "${transport_third_party}/httplib.LICENSE"
        DESTINATION share/licenses/celestianova COMPONENT CelestiaRuntime)
endif()

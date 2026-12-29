# The extension works independently of a DeploymentKit checkout after install.
function(nova_private_service name)
    set(kit "${CMAKE_SOURCE_DIR}/Tools/DeploymentKit")
    foreach(helper IN ITEMS celestia_release fleet_common fleet_secrets fleet_updates
                            fleet_broker fleet_tls private_service registry_migrations)
        install(FILES "${kit}/${helper}.py"
            DESTINATION "Extensions/Services/Infrastructure/${name}/Content/Runtime"
            COMPONENT CelestiaRuntime)
    endforeach()
endfunction()

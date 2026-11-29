cmake_minimum_required(VERSION 3.15)
project(MeshCoreTests LANGUAGES CXX)

include(CTest)

add_executable(MeshCoreLocalContainerTests LocalContainerClientTests.cpp)
target_include_directories(MeshCoreLocalContainerTests PRIVATE ../../../../Source/Public ../../../../Source/ThirdParty)
target_compile_features(MeshCoreLocalContainerTests PRIVATE cxx_std_17)
add_test(NAME MeshCoreLocalContainer COMMAND MeshCoreLocalContainerTests)

add_executable(MeshCoreRegistryTests MeshRegistrySnapshotTests.cpp ../Source/MeshRegistrySnapshot.cpp)
target_include_directories(MeshCoreRegistryTests PRIVATE ../../../../Source/ThirdParty)
target_compile_features(MeshCoreRegistryTests PRIVATE cxx_std_17)
add_test(NAME MeshCoreRegistry COMMAND MeshCoreRegistryTests)

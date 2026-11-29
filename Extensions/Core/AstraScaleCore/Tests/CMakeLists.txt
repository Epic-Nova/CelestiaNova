cmake_minimum_required(VERSION 3.15)
project(AstraScaleCorePolicyTests LANGUAGES CXX)

include(CTest)
add_executable(AstraScaleCoreVerticalPolicyTests VerticalScalingPolicyTests.cpp)
target_include_directories(AstraScaleCoreVerticalPolicyTests PRIVATE ../Source)
target_compile_features(AstraScaleCoreVerticalPolicyTests PRIVATE cxx_std_17)
add_test(NAME AstraScaleCoreVerticalPolicy COMMAND AstraScaleCoreVerticalPolicyTests)

add_executable(AstraScaleCoreShardProfileTests ShardScalingProfileTests.cpp ../Source/ShardScalingProfile.cpp)
target_include_directories(AstraScaleCoreShardProfileTests PRIVATE ../Source ../../../../Source/ThirdParty)
target_compile_features(AstraScaleCoreShardProfileTests PRIVATE cxx_std_17)
add_test(NAME AstraScaleCoreShardProfile COMMAND AstraScaleCoreShardProfileTests)

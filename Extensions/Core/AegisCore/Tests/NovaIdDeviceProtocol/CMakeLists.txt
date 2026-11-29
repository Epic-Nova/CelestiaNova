cmake_minimum_required(VERSION 3.15)
project(NovaIdDeviceProtocolTests LANGUAGES CXX)

enable_testing()
add_executable(NovaIdDeviceProtocolTests
    NovaIdDeviceProtocolTests.cpp ../../Source/NovaIdDeviceProtocol.cpp)
target_compile_features(NovaIdDeviceProtocolTests PRIVATE cxx_std_17)
target_include_directories(NovaIdDeviceProtocolTests PRIVATE
    ../../Source ../../../../../Source/Public ../../../../../Source/ThirdParty)
add_test(NAME NovaIdDeviceProtocol COMMAND NovaIdDeviceProtocolTests)

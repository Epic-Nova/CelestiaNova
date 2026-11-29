cmake_minimum_required(VERSION 3.16)
project(RabbitMQPlanTests LANGUAGES CXX)

enable_testing()
add_executable(RabbitMQPlanTests RabbitMQPlanTests.cpp ../Source/RabbitMQPlan.cpp)
target_include_directories(RabbitMQPlanTests PRIVATE ../Source)
target_compile_features(RabbitMQPlanTests PRIVATE cxx_std_17)
add_test(NAME rabbitmq-plans COMMAND RabbitMQPlanTests)

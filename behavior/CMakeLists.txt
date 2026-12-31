cmake_minimum_required(VERSION 3.16)
project(behavior)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# Keep the link path of sherpa-onnx (outside the system folders) in the installed program.
set(CMAKE_INSTALL_RPATH_USE_LINK_PATH ON)

find_package(yaml-cpp REQUIRED)
find_package(Threads REQUIRED)

# One include root for all of our code: #include "speech/player.hpp", "tests/check.hpp".
include_directories(${PROJECT_SOURCE_DIR})

# Host-only unit tests (no speaker, no ROS, no speech model): ctest in the build directory, or colcon test.
option(BEHAVIOR_TESTS "Build the host-only unit tests" ON)
if(BEHAVIOR_TESTS)
    enable_testing()
endif()

# ---- speech/: the plain part of the speaker program (text checks, robot tone, wav file, queue, config) -------------
# STATIC on purpose: the ROS 2 packages turn BUILD_SHARED_LIBS on, and a shared copy is not installed.

add_library(speech_core STATIC
    speech/tone.cpp
    speech/player.cpp
    speech/settings.cpp
)
target_link_libraries(speech_core PUBLIC yaml-cpp Threads::Threads)

# ---- tests/: host-only tests (plain executables, exit code 0 = pass; tests/check.hpp) ------------------------------

if(BEHAVIOR_TESTS)
    add_executable(test_speech tests/test_speech.cpp)
    target_link_libraries(test_speech PRIVATE speech_core)
    target_compile_definitions(test_speech PRIVATE SPEECH_CONFIG_FILE="${PROJECT_SOURCE_DIR}/config/speech.yaml")
    add_test(NAME speech COMMAND test_speech)
endif()

# ---- ROS 2 node: built when ROS 2 is sourced (colcon build) --------------------------------------------------------
# A plain cmake build without ROS 2 builds the plain part and the host tests; it does not need sherpa-onnx.

option(BEHAVIOR_ROS2 "Build the ROS 2 node when ament_cmake is found" ON)
find_package(ament_cmake QUIET)
set(BEHAVIOR_WITH_ROS2 OFF)
if(BEHAVIOR_ROS2 AND ament_cmake_FOUND)
    set(BEHAVIOR_WITH_ROS2 ON)
endif()

if(BEHAVIOR_WITH_ROS2)
    find_package(rclcpp REQUIRED)
    find_package(humanoid_interfaces REQUIRED)

    # sherpa-onnx (speech model runner): not stored in this repository. Its shared build goes in ~/.local
    # (include/sherpa-onnx/c-api/c-api.h and lib/libsherpa-onnx-c-api.so), or pass -DSHERPA_ONNX_DIR=<folder>.
    set(SHERPA_ONNX_DIR "$ENV{HOME}/.local" CACHE PATH "sherpa-onnx install folder (include/ and lib/)")
    find_path(SHERPA_ONNX_INCLUDE_DIR sherpa-onnx/c-api/c-api.h HINTS ${SHERPA_ONNX_DIR}/include)
    find_library(SHERPA_ONNX_C_API_LIB sherpa-onnx-c-api HINTS ${SHERPA_ONNX_DIR}/lib)
    if(NOT SHERPA_ONNX_INCLUDE_DIR OR NOT SHERPA_ONNX_C_API_LIB)
        message(FATAL_ERROR "sherpa-onnx not found in ${SHERPA_ONNX_DIR}: install its shared build there "
            "(include/sherpa-onnx/c-api/c-api.h, lib/libsherpa-onnx-c-api.so) or pass -DSHERPA_ONNX_DIR=<folder>")
    endif()

    add_executable(speech
        speech/main.cpp
        speech/voice.cpp
    )
    target_include_directories(speech PRIVATE ${SHERPA_ONNX_INCLUDE_DIR})
    target_link_libraries(speech PRIVATE
        speech_core
        rclcpp::rclcpp
        ${humanoid_interfaces_TARGETS}
        ${SHERPA_ONNX_C_API_LIB}
    )
    # The default config is the one of this source folder; its model_dir points next to it.
    target_compile_definitions(speech PRIVATE SPEECH_DEFAULT_CONFIG="${PROJECT_SOURCE_DIR}/config/speech.yaml")

    install(TARGETS speech RUNTIME DESTINATION lib/${PROJECT_NAME})
    install(DIRECTORY config DESTINATION share/${PROJECT_NAME})

    ament_package()
endif()

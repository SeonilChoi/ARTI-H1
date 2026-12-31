cmake_minimum_required(VERSION 3.16)
project(perception)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    add_compile_options(-Wall -Wextra)
endif()

# ---- src/: the pose judge rules (no ROS) ----------------------------------------------------------------------------
# One include root for the sources (#include "localization/judge.hpp") and one for the tests ("tests/check.hpp").

add_library(pose_judge_rules STATIC src/localization/judge.cpp)
target_include_directories(pose_judge_rules PUBLIC ${PROJECT_SOURCE_DIR}/src)

# ---- tests/: host-only tests (plain executables, exit code 0 = pass; tests/check.hpp) -------------------------------
# ctest in the build directory, or colcon test. They need no ROS.

option(PERCEPTION_TESTS "Build the host-only unit tests" ON)
if(PERCEPTION_TESTS)
    enable_testing()

    add_executable(test_judge tests/test_judge.cpp)
    target_include_directories(test_judge PRIVATE ${PROJECT_SOURCE_DIR})
    target_link_libraries(test_judge PRIVATE pose_judge_rules)
    add_test(NAME judge COMMAND test_judge)

    add_executable(test_judge_report tests/test_judge_report.cpp)
    target_include_directories(test_judge_report PRIVATE ${PROJECT_SOURCE_DIR})
    target_link_libraries(test_judge_report PRIVATE pose_judge_rules)
    add_test(NAME judge_report COMMAND test_judge_report)
endif()

# ---- ROS 2 package, built when ROS 2 is sourced (colcon build) ------------------------------------------------------
# A plain cmake build without ROS 2 builds the rules library and the host tests only.

find_package(ament_cmake QUIET)
if(ament_cmake_FOUND)
    find_package(ament_cmake_python REQUIRED)
    find_package(rclcpp REQUIRED)
    find_package(std_msgs REQUIRED)
    find_package(sensor_msgs REQUIRED)
    find_package(geometry_msgs REQUIRED)
    find_package(diagnostic_msgs REQUIRED)

    # The node: ros2 run perception pose_judge
    add_executable(pose_judge src/localization/judge_node.cpp)
    target_link_libraries(pose_judge PRIVATE
        pose_judge_rules
        rclcpp::rclcpp
        ${std_msgs_TARGETS}
        ${sensor_msgs_TARGETS}
        ${geometry_msgs_TARGETS}
        ${diagnostic_msgs_TARGETS}
    )
    install(TARGETS pose_judge RUNTIME DESTINATION lib/${PROJECT_NAME})

    # The Python package (one-off tools and what they share) and its tools: ros2 run perception <tool>
    ament_python_install_package(${PROJECT_NAME})
    install(PROGRAMS
        scripts/record
        scripts/marker_sheet
        scripts/stream_intervals
        DESTINATION lib/${PROJECT_NAME}
    )

    install(DIRECTORY launch config
        DESTINATION share/${PROJECT_NAME}
        PATTERN "__pycache__" EXCLUDE
    )

    ament_package()
endif()

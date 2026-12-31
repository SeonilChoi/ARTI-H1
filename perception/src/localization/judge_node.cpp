// pose_judge: publishes whether the pose in the map may be used (rules in judge.hpp).
//
//     ros2 run perception pose_judge --ros-args --params-file <robot config>/pose_judge.yaml
//
//     sub  <cloud_topic>      sensor_msgs/PointCloud2       the LiDAR is alive, and how many points it sees
//     sub  <pose_topic>       geometry_msgs/PoseWithCovarianceStamped   the localizer's pose and uncertainty
//     sub  <health_topic>     diagnostic_msgs/DiagnosticArray   optional: the localizer's health report
//     sub  <alignment_topic>  diagnostic_msgs/DiagnosticArray   optional: the localizer's verdict on each scan match
//     pub  perception/pose_known   std_msgs/Bool      false = pose unknown (the safe side)
//     pub  perception/pose_state   std_msgs/String    json: known, reason, position_std, yaw_std, x, y, age
//
// Both outputs are sent at `rate_hz` whether or not anything arrives, so silence from this node also means unknown
// to whoever listens. This node only listens and reports: it sends nothing to the controller and cannot move or stop
// the robot. Turning "unknown" into a protective stop is the receiver's job.
// These two topics are a stand-in inside the robot until the I5 message exists in interfaces.
//
// Every limit is a required parameter (no defaults): they are robot values and live in the robot's config.

#include <chrono>
#include <cstdint>
#include <cstdio>
#include <exception>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "diagnostic_msgs/msg/diagnostic_array.hpp"
#include "geometry_msgs/msg/pose_with_covariance_stamped.hpp"
#include "rclcpp/create_timer.hpp"
#include "rclcpp/rclcpp.hpp"
#include "sensor_msgs/msg/point_cloud2.hpp"
#include "std_msgs/msg/bool.hpp"
#include "std_msgs/msg/string.hpp"

#include "localization/judge.hpp"

namespace {

using diagnostic_msgs::msg::DiagnosticArray;
using geometry_msgs::msg::PoseWithCovarianceStamped;
using sensor_msgs::msg::PointCloud2;

// Seconds on the monotonic clock.
double monotonic() {
    return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

// A parameter with a fixed type and no default; throws when it is not set or has another type.
template <typename T>
T required(rclcpp::Node& node, const std::string& name, rclcpp::ParameterType type) {
    return node.declare_parameter(name, type).get<T>();
}

}   // namespace

int main(int argc, char** argv) {
    rclcpp::init(argc, argv);
    auto node = std::make_shared<rclcpp::Node>("pose_judge");

    std::string cloud_topic, pose_topic, health_topic, health_name, alignment_topic, alignment_name, alignment_key;
    std::vector<std::string> alignment_ok_values;
    double rate_hz = 0.0;
    std::int64_t health_fail_level = 0;
    pose_judge::Limits limits{};
    try {
        const auto string_type = rclcpp::ParameterType::PARAMETER_STRING;
        const auto double_type = rclcpp::ParameterType::PARAMETER_DOUBLE;
        const auto integer_type = rclcpp::ParameterType::PARAMETER_INTEGER;
        cloud_topic = required<std::string>(*node, "cloud_topic", string_type);
        pose_topic = required<std::string>(*node, "pose_topic", string_type);
        rate_hz = required<double>(*node, "rate_hz", double_type);
        // health_topic "" = do not use the health report; health_name = part of the status name to watch;
        // health_fail_level 1 WARN, 2 ERROR, 3 STALE
        health_topic = required<std::string>(*node, "health_topic", string_type);
        health_name = required<std::string>(*node, "health_name", string_type);
        health_fail_level = required<std::int64_t>(*node, "health_fail_level", integer_type);
        // alignment_topic "" = do not use the scan-match verdict; alignment_name = exact status name;
        // alignment_key = key whose value is the verdict
        alignment_topic = required<std::string>(*node, "alignment_topic", string_type);
        alignment_name = required<std::string>(*node, "alignment_name", string_type);
        alignment_key = required<std::string>(*node, "alignment_key", string_type);
        alignment_ok_values = required<std::vector<std::string>>(*node, "alignment_ok_values",
                                                                 rclcpp::ParameterType::PARAMETER_STRING_ARRAY);
        limits.cloud_timeout = required<double>(*node, "cloud_timeout", double_type);
        limits.pose_timeout = required<double>(*node, "pose_timeout", double_type);
        limits.max_position_std = required<double>(*node, "max_position_std", double_type);
        limits.max_yaw_std = required<double>(*node, "max_yaw_std", double_type);
        limits.min_points = required<std::int64_t>(*node, "min_points", integer_type);
        limits.max_speed = required<double>(*node, "max_speed", double_type);
        limits.jump_margin = required<double>(*node, "jump_margin", double_type);
        limits.recover_time = required<double>(*node, "recover_time", double_type);
        pose_judge::check_limits(limits);
        if (!(rate_hz > 0.0)) throw std::invalid_argument("rate_hz must be > 0");
    } catch (const std::exception& e) {   // a missing or wrong parameter: do not run with guessed limits
        std::fprintf(stderr, "[pose_judge] parameter error: %s\n", e.what());
        node.reset();
        rclcpp::shutdown();
        return 2;
    }

    pose_judge::PoseJudge judge(limits);
    std::optional<double> last_x, last_y, last_time;
    bool health_verdict = true;
    bool alignment_verdict = true;

    auto cloud_sub = node->create_subscription<PointCloud2>(
        cloud_topic, rclcpp::SensorDataQoS(), [&](PointCloud2::ConstSharedPtr m) {
            judge.on_cloud(monotonic(), static_cast<std::int64_t>(m->width) * static_cast<std::int64_t>(m->height));
        });

    auto pose_sub = node->create_subscription<PoseWithCovarianceStamped>(
        pose_topic, 10, [&](PoseWithCovarianceStamped::ConstSharedPtr m) {
            const double now = monotonic();
            const auto& p = m->pose.pose.position;
            judge.on_pose(now, p.x, p.y, m->pose.covariance.data(), m->pose.covariance.size());
            last_x = p.x;
            last_y = p.y;
            last_time = now;
        });

    rclcpp::Subscription<DiagnosticArray>::SharedPtr health_sub;
    if (!health_topic.empty()) {
        health_sub = node->create_subscription<DiagnosticArray>(
            health_topic, 10, [&](DiagnosticArray::ConstSharedPtr m) {
                const std::optional<bool> ok = pose_judge::diagnostics_ok(m->status, health_name, health_fail_level);
                if (ok) {
                    health_verdict = *ok;
                    judge.on_alignment(health_verdict && alignment_verdict);
                }
            });
    }

    rclcpp::Subscription<DiagnosticArray>::SharedPtr alignment_sub;
    if (!alignment_topic.empty()) {
        alignment_sub = node->create_subscription<DiagnosticArray>(
            alignment_topic, 10, [&](DiagnosticArray::ConstSharedPtr m) {
                const std::optional<bool> ok =
                    pose_judge::alignment_ok(m->status, alignment_name, alignment_key, alignment_ok_values);
                if (ok) {
                    alignment_verdict = *ok;
                    judge.on_alignment(health_verdict && alignment_verdict);
                }
            });
    }

    const rclcpp::QoS out_qos = rclcpp::QoS(1).reliable();
    auto known_pub = node->create_publisher<std_msgs::msg::Bool>("perception/pose_known", out_qos);
    auto state_pub = node->create_publisher<std_msgs::msg::String>("perception/pose_state", out_qos);

    std::optional<std::pair<bool, pose_judge::Reason>> previous;

    // The node's clock, as before: the period follows use_sim_time; the judge itself always uses monotonic time.
    auto timer = rclcpp::create_timer(
        node, node->get_clock(), rclcpp::Duration::from_seconds(1.0 / rate_hz), [&]() {
            const double now = monotonic();
            const pose_judge::Verdict v = judge.evaluate(now);

            std_msgs::msg::Bool known;
            known.data = v.known;
            known_pub->publish(known);

            std::optional<double> age;
            if (last_time) age = pose_judge::round3(now - *last_time);
            std_msgs::msg::String state;
            state.data = pose_judge::state_json(v, last_x, last_y, age);
            state_pub->publish(state);

            const std::pair<bool, pose_judge::Reason> current(v.known, v.reason);
            if (!previous || *previous != current) {
                previous = current;
                RCLCPP_INFO(node->get_logger(), "pose %s (%s)", v.known ? "KNOWN" : "UNKNOWN",
                            pose_judge::reason_text(v.reason));
            }
        });

    rclcpp::spin(node);   // returns on Ctrl-C
    rclcpp::shutdown();
    return 0;
}

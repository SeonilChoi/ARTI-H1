#ifndef LOCALIZATION_JUDGE_HPP_
#define LOCALIZATION_JUDGE_HPP_

// Is the robot's pose in the map known? Pure rules: no ROS, no clock, no I/O (tests/test_judge.cpp).
//
// The localizer says where the robot is; this says whether that answer may be used. "Unknown" is the safe side:
// no data, old data, a wide covariance, a failed scan match and a jump that no robot could make all mean unknown,
// and so does the time right after start. Known comes back only after the inputs were good for a while.

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>

namespace pose_judge {

enum class Reason {
    Ok,
    Starting,     // nothing good seen yet
    NoCloud,      // the LiDAR stopped sending (unplugged, covered driver, dead link)
    NoPose,       // the localizer stopped answering
    BadValue,     // NaN / infinite pose or covariance
    Covariance,   // the localizer's own uncertainty is too wide
    Alignment,    // the localizer reports a failed or lost scan match
    FewPoints,    // too few points in the cloud (sensor covered)
    Jump,         // the pose moved faster than the robot can
    Recovering,   // inputs are good again, waiting out recover_time
};

// The text sent in pose_state and written to the log ("ok", "starting", "no_cloud", ...).
const char* reason_text(Reason reason);

// All values come from the robot's config file; none has a default here on purpose.
struct Limits {
    double cloud_timeout;      // s without a point cloud
    double pose_timeout;       // s without a pose from the localizer
    double max_position_std;   // m, larger of the x and y standard deviations
    double max_yaw_std;        // rad
    std::int64_t min_points;   // points per cloud; 0 turns the check off
    double max_speed;          // m/s, faster pose changes are jumps; 0 turns the check off
    double jump_margin;        // m, allowed on top of max_speed * dt (localizer noise)
    double recover_time;       // s of good inputs before the pose counts as known again
};

// Throws std::invalid_argument when a limit is out of range.
void check_limits(const Limits& limits);

struct Verdict {
    bool known;
    Reason reason;
    std::optional<double> position_std;   // m, from the last pose (empty before the first)
    std::optional<double> yaw_std;        // rad
};

// Larger standard deviation of x and y from a row-major 6x6 pose covariance (x, y, z, roll, pitch, yaw).
double position_std(const double* covariance);
double yaw_std(const double* covariance);

// Feed it what arrives (on_cloud, on_pose, on_alignment) and ask evaluate(now). Times are one monotonic clock.
class PoseJudge {
public:
    explicit PoseJudge(const Limits& limits);   // throws like check_limits

    void on_cloud(double now, std::int64_t points);
    // The localizer's own verdict on its last scan match, when it gives one (diagnostics, status topic).
    void on_alignment(bool ok);
    // covariance: `size` values; anything but 36 counts as a bad value.
    void on_pose(double now, double x, double y, const double* covariance, std::size_t size);
    Verdict evaluate(double now);

private:
    std::optional<Reason> fault(double now) const;

    Limits limits_;
    std::optional<double> cloud_time_;
    std::int64_t cloud_points_ = 0;
    std::optional<double> pose_time_;
    bool have_pose_xy_ = false;
    double pose_x_ = 0.0;
    double pose_y_ = 0.0;
    std::optional<double> position_std_;
    std::optional<double> yaw_std_;
    bool bad_value_ = false;
    bool alignment_ok_ = true;
    bool jump_ = false;
    std::optional<double> good_since_;
    bool was_known_ = false;
};

// ---- reading the localizer's diagnostics (any status type with .name, .level and .values of .key / .value) --------

// Empty when no status name contains name_contains, else whether every matching one is below fail_level.
template <typename Statuses>
std::optional<bool> diagnostics_ok(const Statuses& statuses, const std::string& name_contains,
                                   std::int64_t fail_level) {
    bool found = false;
    std::int64_t worst = 0;
    for (const auto& s : statuses) {
        if (s.name.find(name_contains) == std::string::npos) continue;
        const std::int64_t level = static_cast<std::int64_t>(s.level);
        worst = found ? std::max(worst, level) : level;
        found = true;
    }
    if (!found) return std::nullopt;
    return worst < fail_level;
}

// Empty when no status is named status_name, else whether the `key` value of the first such status is one of
// ok_values. A matching status without the key counts as not ok: an answer we cannot read is not a good answer.
template <typename Statuses>
std::optional<bool> alignment_ok(const Statuses& statuses, const std::string& status_name, const std::string& key,
                                 const std::vector<std::string>& ok_values) {
    for (const auto& s : statuses) {
        if (s.name != status_name) continue;
        bool have_value = false;
        std::string value;
        for (const auto& kv : s.values) {
            if (kv.key == key) {   // the last one wins
                value = kv.value;
                have_value = true;
            }
        }
        return have_value && std::find(ok_values.begin(), ok_values.end(), value) != ok_values.end();
    }
    return std::nullopt;
}

// ---- the pose_state text -------------------------------------------------------------------------------------------

// Shortest text that reads back as the same number, laid out like Python's repr ("0.0", "0.01", "1e-05", "NaN").
std::string float_text(double value);

// Rounded to 3 decimals (the age in pose_state).
double round3(double value);

// {"known": ..., "reason": "...", "position_std": ..., "yaw_std": ..., "x": ..., "y": ..., "age": ...}; an empty
// value is written as null.
std::string state_json(const Verdict& verdict, std::optional<double> x, std::optional<double> y,
                       std::optional<double> age);

}   // namespace pose_judge

#endif   // LOCALIZATION_JUDGE_HPP_

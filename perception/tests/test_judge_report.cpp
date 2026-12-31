// Host-only test of the parts of src/localization/judge.hpp around the rules: reading the localizer's diagnostics
// and writing the pose_state text.

#include <cstdint>
#include <limits>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include "localization/judge.hpp"
#include "tests/check.hpp"

namespace {

using pose_judge::alignment_ok;
using pose_judge::diagnostics_ok;
using pose_judge::float_text;

// Same member names as diagnostic_msgs/KeyValue and DiagnosticStatus (level is a byte there too).
struct KeyValue {
    std::string key;
    std::string value;
};

struct Status {
    std::string name;
    std::uint8_t level;
    std::vector<KeyValue> values;
};

Status status(const std::string& name, std::uint8_t level, std::vector<KeyValue> values = {}) {
    return Status{name, level, std::move(values)};
}

bool is_none(const std::optional<bool>& v) { return !v.has_value(); }
bool is_true(const std::optional<bool>& v) { return v.has_value() && *v; }
bool is_false(const std::optional<bool>& v) { return v.has_value() && !*v; }

void test_no_matching_status_gives_no_verdict() {
    CHECK(is_none(diagnostics_ok(std::vector<Status>{status("camera: frames", 2)}, "localization", 2)));
    CHECK(is_none(diagnostics_ok(std::vector<Status>{}, "localization", 2)));
}

void test_level_below_fail_is_ok() {
    CHECK(is_true(diagnostics_ok(std::vector<Status>{status("lidar_localization: alignment", 0)}, "localization", 2)));
    CHECK(is_true(diagnostics_ok(std::vector<Status>{status("lidar_localization: alignment", 1)}, "localization", 2)));
    CHECK(is_false(diagnostics_ok(std::vector<Status>{status("lidar_localization: alignment", 1)}, "localization", 1)));
}

void test_worst_matching_status_counts() {
    const std::vector<Status> statuses{status("lidar_localization: a", 0), status("lidar_localization: b", 2),
                                       status("other", 0)};
    CHECK(is_false(diagnostics_ok(statuses, "localization", 2)));
    // a worse status that does not match is not counted
    const std::vector<Status> other_bad{status("lidar_localization: a", 0), status("other", 3)};
    CHECK(is_true(diagnostics_ok(other_bad, "localization", 2)));
}

void test_byte_levels() {
    // the level is a byte: it must be compared as a number
    CHECK(is_false(diagnostics_ok(std::vector<Status>{status("lidar_localization: a", 0x02)}, "localization", 2)));
    CHECK(is_true(diagnostics_ok(std::vector<Status>{status("lidar_localization: a", 0x00)}, "localization", 2)));
    CHECK(is_true(diagnostics_ok(std::vector<Status>{status("lidar_localization: a", 200)}, "localization", 201)));
}

void test_alignment_verdict() {
    const std::vector<std::string> ok{"healthy"};
    const std::string name = "localizer/alignment";
    const std::string key = "failure_category";
    CHECK(is_none(alignment_ok(std::vector<Status>{}, name, key, ok)));
    CHECK(is_none(alignment_ok(std::vector<Status>{status("other", 0, {{key, "bad_match"}})}, name, key, ok)));
    CHECK(is_true(alignment_ok(std::vector<Status>{status(name, 0, {{key, "healthy"}})}, name, key, ok)));
    CHECK(is_false(alignment_ok(std::vector<Status>{status(name, 0, {{key, "bad_match"}})}, name, key, ok)));
    CHECK(is_false(alignment_ok(std::vector<Status>{status(name, 0, {{"other", "x"}})}, name, key, ok)));
}

void test_float_text() {
    CHECK(float_text(0.0) == "0.0");
    CHECK(float_text(-0.0) == "-0.0");
    CHECK(float_text(1.0) == "1.0");
    CHECK(float_text(-12.5) == "-12.5");
    CHECK(float_text(0.01) == "0.01");
    CHECK(float_text(0.1 + 0.2) == "0.30000000000000004");
    CHECK(float_text(0.0001) == "0.0001");
    CHECK(float_text(0.00001) == "1e-05");
    CHECK(float_text(0.000015) == "1.5e-05");
    CHECK(float_text(123456789.0) == "123456789.0");
    CHECK(float_text(1e15) == "1000000000000000.0");
    CHECK(float_text(1e16) == "1e+16");
    CHECK(float_text(1.5e300) == "1.5e+300");
    CHECK(float_text(std::numeric_limits<double>::quiet_NaN()) == "NaN");
    CHECK(float_text(std::numeric_limits<double>::infinity()) == "Infinity");
    CHECK(float_text(-std::numeric_limits<double>::infinity()) == "-Infinity");
}

void test_round3() {
    CHECK(pose_judge::round3(0.0) == 0.0);
    CHECK(pose_judge::round3(0.0124) == 0.012);
    CHECK(pose_judge::round3(0.0126) == 0.013);
    CHECK(pose_judge::round3(12.3456) == 12.346);
    CHECK(pose_judge::round3(2.0) == 2.0);
}

void test_state_json() {
    using pose_judge::Reason;
    using pose_judge::Verdict;
    const Verdict starting{false, Reason::Starting, std::nullopt, std::nullopt};
    CHECK(pose_judge::state_json(starting, std::nullopt, std::nullopt, std::nullopt) ==
          "{\"known\": false, \"reason\": \"starting\", \"position_std\": null, \"yaw_std\": null, "
          "\"x\": null, \"y\": null, \"age\": null}");
    const Verdict ok{true, Reason::Ok, 0.01, 0.02};
    CHECK(pose_judge::state_json(ok, 1.5, -2.0, 0.012) ==
          "{\"known\": true, \"reason\": \"ok\", \"position_std\": 0.01, \"yaw_std\": 0.02, "
          "\"x\": 1.5, \"y\": -2.0, \"age\": 0.012}");
}

void test_reason_text() {
    using pose_judge::Reason;
    using pose_judge::reason_text;
    CHECK(std::string(reason_text(Reason::Ok)) == "ok");
    CHECK(std::string(reason_text(Reason::Starting)) == "starting");
    CHECK(std::string(reason_text(Reason::NoCloud)) == "no_cloud");
    CHECK(std::string(reason_text(Reason::NoPose)) == "no_pose");
    CHECK(std::string(reason_text(Reason::BadValue)) == "bad_value");
    CHECK(std::string(reason_text(Reason::Covariance)) == "covariance");
    CHECK(std::string(reason_text(Reason::Alignment)) == "alignment");
    CHECK(std::string(reason_text(Reason::FewPoints)) == "few_points");
    CHECK(std::string(reason_text(Reason::Jump)) == "jump");
    CHECK(std::string(reason_text(Reason::Recovering)) == "recovering");
}

}   // namespace

int main() {
    test_no_matching_status_gives_no_verdict();
    test_level_below_fail_is_ok();
    test_worst_matching_status_counts();
    test_byte_levels();
    test_alignment_verdict();
    test_float_text();
    test_round3();
    test_state_json();
    test_reason_text();
    return test::result("test_judge_report");
}

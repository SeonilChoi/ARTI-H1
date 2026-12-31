// Host-only test of src/localization/judge.hpp: the pose-known rules.

#include <cmath>
#include <limits>
#include <stdexcept>
#include <vector>

#include "localization/judge.hpp"
#include "tests/check.hpp"

namespace {

using pose_judge::Limits;
using pose_judge::PoseJudge;
using pose_judge::Reason;
using pose_judge::Verdict;

const Limits LIMITS{0.5, 1.0, 0.05, 0.05, 1000, 0.5, 0.05, 2.0};

bool near(double a, double b) { return std::abs(a - b) <= 1e-6 * std::abs(b) + 1e-12; }

std::vector<double> cov(double std_xy = 0.01, double std_yaw = 0.01) {
    std::vector<double> c(36, 0.0);
    c[0] = c[7] = std_xy * std_xy;
    c[35] = std_yaw * std_yaw;
    return c;
}

struct Feed {
    double x = 0.0;
    double y = 0.0;
    std::vector<double> covariance = cov();
    long long points = 5000;
    bool cloud = true;
    bool pose = true;
};

// Feed steady inputs from t0 to t1 (every 0.1 s) and return the last verdict.
Verdict run(PoseJudge& judge, double t0, double t1, const Feed& feed = Feed()) {
    Verdict verdict{false, Reason::Starting, std::nullopt, std::nullopt};
    for (double t = t0; t <= t1 + 1e-9; t += 0.1) {
        if (feed.cloud) judge.on_cloud(t, feed.points);
        if (feed.pose) judge.on_pose(t, feed.x, feed.y, feed.covariance.data(), feed.covariance.size());
        verdict = judge.evaluate(t);
    }
    return verdict;
}

void pose(PoseJudge& judge, double t, double x, double y, const std::vector<double>& covariance) {
    judge.on_pose(t, x, y, covariance.data(), covariance.size());
}

bool limits_refused(const Limits& limits) {
    try {
        pose_judge::check_limits(limits);
    } catch (const std::invalid_argument&) {
        return true;
    }
    return false;
}

void test_covariance_helpers() {
    std::vector<double> c = cov(0.03, 0.02);
    c[0] = 0.04 * 0.04;
    CHECK(near(pose_judge::position_std(c.data()), 0.04));
    CHECK(near(pose_judge::yaw_std(c.data()), 0.02));
}

void test_unknown_before_any_input() {
    PoseJudge j(LIMITS);
    const Verdict v = j.evaluate(0.0);
    CHECK(!v.known);
    CHECK(v.reason == Reason::Starting);
    CHECK(!v.position_std && !v.yaw_std);
}

void test_known_only_after_recover_time() {
    PoseJudge j(LIMITS);
    CHECK(run(j, 0.0, 1.9).reason == Reason::Recovering);
    const Verdict v = run(j, 2.0, 2.1);
    CHECK(v.known);
    CHECK(v.reason == Reason::Ok);
    CHECK(v.position_std && near(*v.position_std, 0.01));
}

void test_cloud_stops_means_unknown() {
    PoseJudge j(LIMITS);
    CHECK(run(j, 0.0, 3.0).known);
    // LiDAR unplugged: the localizer may keep publishing its last pose, the cloud does not come
    Feed no_cloud;
    no_cloud.cloud = false;
    Verdict v = run(j, 3.1, 3.4, no_cloud);
    CHECK(v.known);   // still inside cloud_timeout
    v = run(j, 3.5, 4.0, no_cloud);
    CHECK(!v.known);
    CHECK(v.reason == Reason::NoCloud);
}

void test_pose_stops_means_unknown() {
    PoseJudge j(LIMITS);
    CHECK(run(j, 0.0, 3.0).known);
    Feed no_pose;
    no_pose.pose = false;
    const Verdict v = run(j, 3.1, 4.5, no_pose);
    CHECK(!v.known);
    CHECK(v.reason == Reason::NoPose);
}

void test_covered_sensor_few_points() {
    PoseJudge j(LIMITS);
    CHECK(run(j, 0.0, 3.0).known);
    Feed covered;
    covered.points = 200;
    const Verdict v = run(j, 3.1, 3.2, covered);
    CHECK(!v.known);
    CHECK(v.reason == Reason::FewPoints);
}

void test_wide_covariance() {
    PoseJudge j(LIMITS);
    CHECK(run(j, 0.0, 3.0).known);
    Feed wide_xy;
    wide_xy.covariance = cov(0.2);
    CHECK(run(j, 3.1, 3.2, wide_xy).reason == Reason::Covariance);

    PoseJudge k(LIMITS);
    Feed wide_yaw;
    wide_yaw.covariance = cov(0.01, 0.3);
    CHECK(run(k, 0.0, 3.0, wide_yaw).reason == Reason::Covariance);
}

void test_alignment_failure_overrides_a_tight_covariance() {
    PoseJudge j(LIMITS);
    CHECK(run(j, 0.0, 3.0).known);
    j.on_alignment(false);
    const Verdict v = run(j, 3.1, 3.2);
    CHECK(!v.known);
    CHECK(v.reason == Reason::Alignment);
    j.on_alignment(true);
    CHECK(run(j, 3.3, 3.4).reason == Reason::Recovering);
    CHECK(run(j, 3.5, 5.4).known);
}

void test_nan_pose_and_short_covariance() {
    PoseJudge j(LIMITS);
    CHECK(run(j, 0.0, 3.0).known);
    j.on_cloud(3.1, 5000);
    pose(j, 3.1, std::numeric_limits<double>::quiet_NaN(), 0.0, cov());
    CHECK(j.evaluate(3.1).reason == Reason::BadValue);
    pose(j, 3.2, 0.0, 0.0, std::vector<double>(6, 0.0));
    j.on_cloud(3.2, 5000);
    CHECK(j.evaluate(3.2).reason == Reason::BadValue);
}

void test_jump_and_walking_speed() {
    PoseJudge j(LIMITS);
    CHECK(run(j, 0.0, 3.0).known);
    // walking at 0.3 m/s is not a jump
    double t = 3.0;
    double x = 0.0;
    for (int i = 0; i < 20; ++i) {
        t += 0.1;
        x += 0.03;
        j.on_cloud(t, 5000);
        pose(j, t, x, 0.0, cov());
        CHECK(j.evaluate(t).known);
    }
    // 1 m in one step is
    t += 0.1;
    j.on_cloud(t, 5000);
    pose(j, t, x + 1.0, 0.0, cov());
    const Verdict v = j.evaluate(t);
    CHECK(!v.known);
    CHECK(v.reason == Reason::Jump);
    // afterwards it has to earn the recover time again
    Feed moved;
    moved.x = x + 1.0;
    CHECK(run(j, t + 0.1, t + 1.0, moved).reason == Reason::Recovering);
    CHECK(run(j, t + 1.1, t + 2.3, moved).known);
}

void test_fault_during_recovery_restarts_the_wait() {
    PoseJudge j(LIMITS);
    CHECK(run(j, 0.0, 1.5).reason == Reason::Recovering);
    Feed covered;
    covered.points = 10;
    CHECK(run(j, 1.6, 1.7, covered).reason == Reason::FewPoints);
    CHECK(run(j, 1.8, 3.7).reason == Reason::Recovering);   // 1.9 s after the fault cleared
    CHECK(run(j, 3.8, 3.9).known);
}

void test_checks_can_be_turned_off() {
    const Limits limits{0.5, 1.0, 0.05, 0.05, 0, 0.0, 0.0, 0.1};
    PoseJudge j(limits);
    Feed empty_cloud;
    empty_cloud.points = 0;
    CHECK(run(j, 0.0, 1.0, empty_cloud).known);
    j.on_cloud(1.1, 0);
    pose(j, 1.1, 50.0, 0.0, cov());
    CHECK(j.evaluate(1.1).known);
}

void test_limits_are_checked() {
    CHECK(limits_refused(Limits{0.0, 1.0, 0.05, 0.05, 0, 0.0, 0.0, 1.0}));
    CHECK(limits_refused(Limits{0.5, 1.0, 0.05, 0.05, -1, 0.0, 0.0, 1.0}));
    CHECK(!limits_refused(LIMITS));
    // the judge refuses them too
    bool thrown = false;
    try {
        PoseJudge j(Limits{0.0, 1.0, 0.05, 0.05, 0, 0.0, 0.0, 1.0});
    } catch (const std::invalid_argument&) {
        thrown = true;
    }
    CHECK(thrown);
}

}   // namespace

int main() {
    test_covariance_helpers();
    test_unknown_before_any_input();
    test_known_only_after_recover_time();
    test_cloud_stops_means_unknown();
    test_pose_stops_means_unknown();
    test_covered_sensor_few_points();
    test_wide_covariance();
    test_alignment_failure_overrides_a_tight_covariance();
    test_nan_pose_and_short_covariance();
    test_jump_and_walking_speed();
    test_fault_during_recovery_restarts_the_wait();
    test_checks_can_be_turned_off();
    test_limits_are_checked();
    return test::result("test_judge");
}

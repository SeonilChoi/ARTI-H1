#include "localization/judge.hpp"

#include <charconv>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <stdexcept>

namespace pose_judge {

const char* reason_text(Reason reason) {
    switch (reason) {
        case Reason::Ok: return "ok";
        case Reason::Starting: return "starting";
        case Reason::NoCloud: return "no_cloud";
        case Reason::NoPose: return "no_pose";
        case Reason::BadValue: return "bad_value";
        case Reason::Covariance: return "covariance";
        case Reason::Alignment: return "alignment";
        case Reason::FewPoints: return "few_points";
        case Reason::Jump: return "jump";
        case Reason::Recovering: return "recovering";
    }
    return "";
}

void check_limits(const Limits& limits) {
    // !(v > 0) on purpose: NaN is refused too.
    if (!(limits.cloud_timeout > 0.0)) throw std::invalid_argument("cloud_timeout must be > 0");
    if (!(limits.pose_timeout > 0.0)) throw std::invalid_argument("pose_timeout must be > 0");
    if (!(limits.max_position_std > 0.0)) throw std::invalid_argument("max_position_std must be > 0");
    if (!(limits.max_yaw_std > 0.0)) throw std::invalid_argument("max_yaw_std must be > 0");
    if (!(limits.recover_time > 0.0)) throw std::invalid_argument("recover_time must be > 0");
    if (limits.min_points < 0 || limits.max_speed < 0.0 || limits.jump_margin < 0.0) {
        throw std::invalid_argument("min_points, max_speed and jump_margin must be >= 0");
    }
}

double position_std(const double* covariance) {
    return std::sqrt(std::max(std::max(covariance[0], covariance[7]), 0.0));
}

double yaw_std(const double* covariance) {
    return std::sqrt(std::max(covariance[35], 0.0));
}

PoseJudge::PoseJudge(const Limits& limits) : limits_(limits) {
    check_limits(limits_);
}

void PoseJudge::on_cloud(double now, std::int64_t points) {
    cloud_time_ = now;
    cloud_points_ = points;
}

void PoseJudge::on_alignment(bool ok) {
    alignment_ok_ = ok;
}

void PoseJudge::on_pose(double now, double x, double y, const double* covariance, std::size_t size) {
    bad_value_ = !(size == 36 && std::isfinite(x) && std::isfinite(y) && std::isfinite(covariance[0]) &&
                   std::isfinite(covariance[7]) && std::isfinite(covariance[35]));
    if (bad_value_) {
        pose_time_ = now;
        return;
    }
    jump_ = false;
    if (limits_.max_speed > 0.0 && have_pose_xy_ && pose_time_) {
        const double dt = std::max(now - *pose_time_, 0.0);
        const double moved = std::hypot(x - pose_x_, y - pose_y_);
        jump_ = moved > limits_.max_speed * dt + limits_.jump_margin;
    }
    pose_time_ = now;
    have_pose_xy_ = true;
    pose_x_ = x;
    pose_y_ = y;
    position_std_ = position_std(covariance);
    yaw_std_ = yaw_std(covariance);
}

std::optional<Reason> PoseJudge::fault(double now) const {
    if (!cloud_time_ && !pose_time_) return Reason::Starting;
    if (!cloud_time_ || now - *cloud_time_ > limits_.cloud_timeout) return Reason::NoCloud;
    if (limits_.min_points > 0 && cloud_points_ < limits_.min_points) return Reason::FewPoints;
    if (!pose_time_ || now - *pose_time_ > limits_.pose_timeout) return Reason::NoPose;
    if (bad_value_) return Reason::BadValue;
    if (!alignment_ok_) return Reason::Alignment;
    if (!position_std_ || *position_std_ > limits_.max_position_std) return Reason::Covariance;
    if (!yaw_std_ || *yaw_std_ > limits_.max_yaw_std) return Reason::Covariance;
    if (jump_) return Reason::Jump;
    return std::nullopt;
}

Verdict PoseJudge::evaluate(double now) {
    const std::optional<Reason> f = fault(now);
    if (f) {
        good_since_.reset();
        was_known_ = false;
        return Verdict{false, *f, position_std_, yaw_std_};
    }
    if (!good_since_) good_since_ = now;
    if (!was_known_ && now - *good_since_ < limits_.recover_time) {
        return Verdict{false, Reason::Recovering, position_std_, yaw_std_};
    }
    was_known_ = true;
    return Verdict{true, Reason::Ok, position_std_, yaw_std_};
}

std::string float_text(double value) {
    if (std::isnan(value)) return "NaN";
    if (std::isinf(value)) return value > 0.0 ? "Infinity" : "-Infinity";

    // Shortest digits that read back as the same number: [-]d[.ddd]e[+-]XX
    char buffer[48];
    const std::to_chars_result r =
        std::to_chars(buffer, buffer + sizeof(buffer), value, std::chars_format::scientific);
    const std::string s(buffer, r.ptr);
    const std::size_t start = s[0] == '-' ? 1 : 0;
    const std::size_t e = s.find('e');
    std::string digits;
    for (std::size_t i = start; i < e; ++i) {
        if (s[i] != '.') digits += s[i];
    }
    const int exponent = std::atoi(s.c_str() + e + 1);

    std::string out = start == 1 ? "-" : "";
    if (exponent >= -4 && exponent < 16) {
        if (exponent < 0) {
            out += "0." + std::string(static_cast<std::size_t>(-exponent - 1), '0') + digits;
        } else {
            const std::size_t whole = static_cast<std::size_t>(exponent) + 1;
            if (digits.size() < whole) digits.append(whole - digits.size(), '0');
            out += digits.substr(0, whole) + ".";
            out += digits.size() > whole ? digits.substr(whole) : std::string("0");
        }
    } else {
        out += digits.substr(0, 1);
        if (digits.size() > 1) out += "." + digits.substr(1);
        const int magnitude = std::abs(exponent);
        out += exponent < 0 ? "e-" : "e+";
        if (magnitude < 10) out += "0";
        out += std::to_string(magnitude);
    }
    return out;
}

double round3(double value) {
    if (!std::isfinite(value)) return value;
    char buffer[400];   // the longest double written with %.3f has about 315 characters
    std::snprintf(buffer, sizeof(buffer), "%.3f", value);
    return std::strtod(buffer, nullptr);
}

namespace {

std::string number_or_null(const std::optional<double>& value) {
    return value ? float_text(*value) : std::string("null");
}

}   // namespace

std::string state_json(const Verdict& verdict, std::optional<double> x, std::optional<double> y,
                       std::optional<double> age) {
    std::string out = "{\"known\": ";
    out += verdict.known ? "true" : "false";
    out += ", \"reason\": \"";
    out += reason_text(verdict.reason);
    out += "\", \"position_std\": " + number_or_null(verdict.position_std);
    out += ", \"yaw_std\": " + number_or_null(verdict.yaw_std);
    out += ", \"x\": " + number_or_null(x);
    out += ", \"y\": " + number_or_null(y);
    out += ", \"age\": " + number_or_null(age);
    out += "}";
    return out;
}

}   // namespace pose_judge

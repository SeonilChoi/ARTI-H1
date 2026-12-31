// ArtiH1: observation: IMU attitude, contact-aided InEKF state estimate, path frame and the policy observation

#include <algorithm>
#include <array>
#include <cmath>
#include <ctime>
#include <string>
#include <thread>
#include <chrono>
#include <iostream>
#include <stdexcept>

#include <Eigen/Core>
#include <Eigen/Geometry>

#include "hardware/motor/motor_interface.hpp"
#include "hardware/imu/sensor_interface.hpp"
#include "hardware/imu/imu.hpp"

#include "arti_h1/arti_h1.hpp"
#include "arti_h1/arti_h1_common.hpp"

using namespace robot::arti_h1_detail;

// 10-28 16:05 walking log: in every still window after walking the MTi-3 roll / pitch was 1.5-3.4 deg away from the
// accelerometer tilt (robot standing still, so the accelerometer is the truth). Own attitude instead: integrate the
// bias-corrected gyro and pull roll / pitch toward the accelerometer with imu_attitude_gain (1/s), trusting the
// accelerometer less when |a| is far from g (impacts). Offline on that log (gain 0.5-1): still-window error <= 0.4 deg.
// Starts from the MTi orientation (checked against the accelerometer in initialize()); yaw only follows the gyro,
// which is fine because the policy only sees the heading frame.
Eigen::Quaterniond robot::ArtiH1::update_attitude(const sensor_interface::imu_data_t& imu_data,
                                                  const Eigen::Quaterniond& mti_q) {
    const auto now = std::chrono::steady_clock::now();
    if (!attitude_initialized_) {
        attitude_q_ = mti_q;
        attitude_time_ = now;
        attitude_initialized_ = true;
        return attitude_q_;
    }
    const double dt = std::clamp(std::chrono::duration<double>(now - attitude_time_).count(), 0.0, 0.1);
    attitude_time_ = now;

    Eigen::Vector3d omega(imu_data.angular_velocity[0] - imu_gyro_bias_[0],
                          imu_data.angular_velocity[1] - imu_gyro_bias_[1],
                          imu_data.angular_velocity[2] - imu_gyro_bias_[2]);
    const Eigen::Vector3d accel(imu_data.linear_acceleration[0], imu_data.linear_acceleration[1],
                                imu_data.linear_acceleration[2]);
    const double accel_norm = accel.norm();
    if (accel_norm > 1.0) {
        // up direction in the sensor frame: estimated (from the attitude) vs measured (accelerometer)
        const Eigen::Vector3d up = attitude_q_.toRotationMatrix().transpose() * Eigen::Vector3d::UnitZ();
        const double trust = std::exp(-std::pow((accel_norm - 9.81) / 0.5, 2));
        omega += imu_attitude_gain_ * trust * (accel / accel_norm).cross(up);
    }
    const Eigen::Quaterniond omega_q(0.0, omega.x(), omega.y(), omega.z());
    attitude_q_.coeffs() += 0.5 * dt * (attitude_q_ * omega_q).coeffs();
    attitude_q_.normalize();
    return attitude_q_;
}

void robot::ArtiH1::observation() {
    // once per main-loop tick (control loop and observe): safety heartbeat, ESP_STATUS reactions, pad combos
    safety_service();

    observation_.clear();
    observation_.reserve(observation_size_);

    motor_interface::motor_state_t motor_status[NUM_JOINTS]{};
    motor_io_->read(motor_status);
    std::copy(motor_status, motor_status + NUM_JOINTS, last_motor_status_);

    // update kinematics with current motor positions
    Eigen::VectorXd joint_positions = Eigen::VectorXd::Zero(NUM_JOINTS);

    for (const auto& joint_id : joint_ids_) {
        const int joint_index = kinematics_->joint_index(joint_id);
        joint_positions[joint_index] = motor_status[joint_id_to_motor_index_.at(joint_id)].position;
    }

    kinematics_->update(joint_positions);

    // read IMU data
    sensor_interface::imu_data_t imu_data{};
    imu_io_->read(imu_sensor_index_, imu_data);
    for (std::size_t i = 0; i < 4; ++i) last_imu_orientation_[i] = imu_data.orientation[i];
    for (std::size_t i = 0; i < 3; ++i) last_imu_angular_velocity_[i] = imu_data.angular_velocity[i];
    for (std::size_t i = 0; i < 3; ++i) last_imu_linear_acceleration_[i] = imu_data.linear_acceleration[i];
    last_imu_temperature_ = imu_data.temperature;

    // 10-29 09:44 walking log: every IMU field froze at 71.5 s (no more MTi packets) and the policy walked on the
    // stale attitude for 90 s. Real samples never repeat exactly at 60 Hz, so a sample that stops changing = IMU lost.
    const std::array<double, 6> imu_sample{imu_data.angular_velocity[0], imu_data.angular_velocity[1],
                                           imu_data.angular_velocity[2], imu_data.linear_acceleration[0],
                                           imu_data.linear_acceleration[1], imu_data.linear_acceleration[2]};
    const auto now = std::chrono::steady_clock::now();
    if (imu_sample != imu_last_sample_) {
        imu_last_sample_ = imu_sample;
        imu_sample_time_ = now;
        imu_stale_ = false;
    } else if (imu_stale_time_ > 0.0 &&
               std::chrono::duration<double>(now - imu_sample_time_).count() > imu_stale_time_) {
        imu_stale_ = true;
    }

    Eigen::Quaterniond world_q_imu(
        imu_data.orientation[0],
        imu_data.orientation[1],
        imu_data.orientation[2],
        imu_data.orientation[3]
    );
    if (world_q_imu.norm() < 1.0e-8) {
        throw std::runtime_error("[ArtiH1::observation] Invalid IMU orientation.");
    }
    world_q_imu.normalize();
    if (imu_attitude_gain_ > 0.0) world_q_imu = update_attitude(imu_data, world_q_imu);
    last_attitude_ = {world_q_imu.w(), world_q_imu.x(), world_q_imu.y(), world_q_imu.z()};

    const Eigen::Matrix3d world_R_imu = world_q_imu.toRotationMatrix();

    const Eigen::Matrix3d root_R_frame = kinematics_->frame_rotation(imu_frame_id_);

    const Eigen::Matrix3d frame_R_imu = frame_q_imu_.toRotationMatrix();

    const Eigen::Matrix3d root_R_imu = root_R_frame * frame_R_imu;

    const Eigen::Matrix3d world_R_root = world_R_imu * root_R_imu.transpose();

    const double heading = std::atan2(world_R_root(1, 0), world_R_root(0, 0));

    const Eigen::Matrix3d heading_R_world = Eigen::AngleAxisd(
        -heading,
        Eigen::Vector3d::UnitZ()
    ).toRotationMatrix();

    const Eigen::Matrix3d true_heading_R_root = heading_R_world * world_R_root;
    true_tilt_cos_ = true_heading_R_root(2, 2);

    const Eigen::Vector3d angular_velocity_imu(
        imu_data.angular_velocity[0] - imu_gyro_bias_[0],
        imu_data.angular_velocity[1] - imu_gyro_bias_[1],
        imu_data.angular_velocity[2] - imu_gyro_bias_[2]
    );

    if (loco_obs_) {
        // InEKF inputs in the pelvis axes at the IMU (the sim IMU: pelvis orientation, ARTI_H1_IMU_OFFSET_FROM_PELVIS):
        // gyro (bias calibrated), accelerometer (specific force), IMU position in the pelvis frame
        const Eigen::Vector3d accel_imu(imu_data.linear_acceleration[0], imu_data.linear_acceleration[1],
                                        imu_data.linear_acceleration[2]);
        const Eigen::Vector3d imu_root = kinematics_->frame_position(imu_frame_id_) + root_R_frame * imu_translation_;
        loco_estimate(world_R_root, root_R_imu * angular_velocity_imu, root_R_imu * accel_imu, imu_root);
        loco_update_command(motor_status);
        arti_h1_math::ObservationInput in;
        in.path = loco_path_;
        in.pos = loco_pos_;
        in.R = loco_R_;
        in.vel = loco_vel_;
        in.gyro = root_R_imu * angular_velocity_imu;
        for (std::size_t i = 0; i < NUM_JOINTS; ++i) {
            const auto& m = motor_status[joint_id_to_motor_index_.at(kinematics_->joint_id(kPolicyJointNames[i]))];
            in.joint_pos[i] = m.position;
            in.joint_vel[i] = m.velocity;
            in.temperature[i] = m.temperature;
        }
        in.default_pose = default_pose_;
        in.action = previous_actions_;
        in.action_prev = previous_actions2_;
        in.thermal_clip = loco_thermal_clip_;
        in.walking = loco_walking_;
        in.phase = loco_phase_;
        in.g = loco_g_;
        arti_h1_math::build_observation(in, observation_);   // layout in arti_h1/arti_h1_math.hpp
        {
            const Eigen::Vector3d v = loco_R_.transpose() * loco_vel_;
            const Eigen::Vector3d w = root_R_imu * angular_velocity_imu;
            loco_meas_ = {v.x(), v.y(), w.z()};                         // status only (I3 RobotStatus)
        }
        gait_phase_ = loco_walking_ ? loco_phase_ : 0.0;   // logged in the 'phase' column
        return;
    }
}

// ---------------------------------------------------------------------------------------------------------------------
// humanoid_sim (arXiv 2512.16705) support: state estimate, path frame, control input g. Mirrors ArtiH1LocoEnv.

std::array<double, 3> robot::ArtiH1::loco_project_walk(const std::array<double, 3>& g) const {
    // ArtiH1LocoEnv._walk_blend (arti_h1/arti_h1_math.hpp)
    return arti_h1_math::project_walk(g, loco_walk_keys_, loco_walk_range_, loco_knn_);
}

void robot::ArtiH1::loco_estimate(const Eigen::Matrix3d& world_R_root, const Eigen::Vector3d& gyro_root,
                                  const Eigen::Vector3d& accel_root, const Eigen::Vector3d& imu_root) {
    // ArtiH1LocoEnv._estimate: contact-aided InEKF with the body origin at the IMU, pelvis axes. The soles s_i are the
    // leg kinematics relative to the IMU. The policy only sees the pelvis relative to the path frame, which is
    // integrated in the same estimator frame, so the unobservable absolute position / yaw drift does not matter.
    std::array<Eigen::Vector3d, 2> s{};
    for (std::size_t i = 0; i < 2; ++i) {
        s[i] = kinematics_->frame_position(foot_frame_ids_[i]) +
               kinematics_->frame_rotation(foot_frame_ids_[i]) * foot_toe_offsets_[i] - imu_root;
    }
    // one filter step, then (first loco_restart_steps_ estimates) the restart from the MTi-3 attitude, as the env
    const bool restart = !loco_est_init_ || loco_est_steps_ < loco_restart_steps_;
    if (loco_est_init_) {
        loco_ekf_.propagate(gyro_root, accel_root, control_dt_);
        std::array<Eigen::Vector3d, 2> rel{loco_ekf_.R() * s[0], loco_ekf_.R() * s[1]};
        const double zmin = std::min(rel[0].z(), rel[1].z());
        std::array<bool, 2> contact{};
        for (std::size_t i = 0; i < 2; ++i) contact[i] = rel[i].z() - zmin < loco_contact_tolerance_;
        loco_ekf_.correct(s, contact);
    }
    if (restart) loco_ekf_.reset(world_R_root, s);
    ++loco_est_steps_;
    loco_est_init_ = true;
    loco_R_ = loco_ekf_.R();
    const Eigen::Vector3d w = gyro_root - loco_ekf_.gyro_bias();
    loco_pos_ = loco_ekf_.p() - loco_R_ * imu_root;
    loco_vel_ = loco_ekf_.v() - loco_R_ * w.cross(imu_root);
    loco_contact_ = loco_ekf_.contact();
    for (std::size_t i = 0; i < 2; ++i) {
        loco_feet_world_[i] = loco_ekf_.p() + loco_R_ * s[i];
        loco_feet_yaw_[i] = yaw_of(loco_R_ * kinematics_->frame_rotation(foot_frame_ids_[i]));
    }
    loco_root_yaw_ = yaw_of(loco_R_);
    if (restart) loco_reset_path();
}

void robot::ArtiH1::loco_reset_path() {
    // the env starts the path frame at the spawned torso (position, heading)
    loco_path_ = {loco_pos_.x(), loco_pos_.y(), loco_root_yaw_};
    if (!loco_walking_) loco_g_ = loco_g_target_;
}

void robot::ArtiH1::loco_advance() {
    arti_h1_math::AdvanceInput in;
    in.walking = loco_walking_;
    in.dt = control_dt_;
    in.walk_period = loco_walk_period_;
    in.g_target = loco_g_target_;
    in.stand_rate = loco_stand_rate_;
    in.feet_world = loco_feet_world_;
    in.feet_yaw = loco_feet_yaw_;
    in.stand_path_tau = loco_stand_path_tau_;
    in.pos = loco_pos_;
    in.root_yaw = loco_root_yaw_;
    in.path_max_distance = loco_path_max_distance_;
    in.path_max_yaw = loco_path_max_yaw_;
    arti_h1_math::advance(in, loco_phase_, loco_path_, loco_g_);
}

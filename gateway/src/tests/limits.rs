//! Limits come from the robot config file; boundary values pass, just-over values are clipped.

use std::path::Path;

use serde_json::{json, Value};

use super::{settings, setup};
use crate::checks::{clamp, clamp_f64};
use crate::config::DEFAULT_CONFIG;

const EPS: f64 = 1e-3;

fn approx(a: &Value, b: f64) -> bool {
    (a.as_f64().expect("a number") - b).abs() < 1e-9
}

/// The value under a dotted key of a YAML document.
fn dig<'a>(data: &'a serde_yaml::Value, dotted: &str) -> &'a serde_yaml::Value {
    dotted.split('.').fold(data, |node, part| node.get(part).expect("key in yaml"))
}

fn pairs(v: &serde_yaml::Value) -> Vec<(f64, f64)> {
    let list = v.as_sequence().expect("a list of pairs");
    list.iter().map(|p| (p[0].as_f64().expect("min"), p[1].as_f64().expect("max"))).collect()
}

#[test]
fn limits_equal_robot_config() {
    // the gateway config names the robot's own config file and the keys; the test reads both directly
    let s = settings();
    let own: serde_yaml::Value =
        serde_yaml::from_str(&std::fs::read_to_string(DEFAULT_CONFIG).unwrap()).unwrap();
    let robot_file = Path::new(DEFAULT_CONFIG).parent().unwrap().join(own["robot"]["config_file"].as_str().unwrap());
    let robot: serde_yaml::Value = serde_yaml::from_str(&std::fs::read_to_string(robot_file).unwrap()).unwrap();
    let walk = dig(&robot, own["robot"]["walk_range_key"].as_str().unwrap());
    let stand = dig(&robot, own["robot"]["stand_range_key"].as_str().unwrap());
    assert_eq!(s.limits.walk.to_vec(), pairs(walk));
    assert_eq!(s.limits.stand.to_vec(), pairs(stand));
}

#[tokio::test]
async fn walk_axis_boundaries() {
    let names = ["vx", "vy", "wz"];
    for axis in 0..3 {
        let (g, _robot) = setup();
        let (lo, hi) = g.s.limits.walk[axis];
        for (value, expect, clipped) in [(hi, hi, false), (hi + EPS, hi, true), (lo, lo, false), (lo - EPS, lo, true)] {
            let mut v = [json!(0.0), json!(0.0), json!(0.0)];
            v[axis] = json!(value);
            let r = g.walk(&v[0], &v[1], &v[2], &json!(1.0), None).unwrap();
            assert_eq!(r["status"], "started");
            assert!(approx(&r["sent"][names[axis]], expect));
            assert_eq!(r["clipped"].get(names[axis]).is_some(), clipped);
        }
        g.stop(None).unwrap();
    }
}

#[tokio::test]
async fn stand_axis_boundaries() {
    let names = ["dz", "roll", "pitch", "yaw"];
    for axis in 0..4 {
        let (g, _robot) = setup();
        let (lo, hi) = g.s.limits.stand[axis];
        for (value, expect, clipped) in [(hi, hi, false), (hi + EPS, hi, true), (lo, lo, false), (lo - EPS, lo, true)] {
            let mut v = [json!(0.0), json!(0.0), json!(0.0), json!(0.0)];
            v[axis] = json!(value);
            let r = g.set_stand_pose(&v[0], &v[1], &v[2], &v[3], None).unwrap();
            assert!(approx(&r["sent"][names[axis]], expect));
            assert_eq!(r["clipped"].get(names[axis]).is_some(), clipped);
        }
    }
}

#[tokio::test]
async fn duration_clipped_to_max_motion_time() {
    let (g, _robot) = setup();
    let r = g.walk(&json!(0.1), &json!(0), &json!(0), &json!(g.s.max_motion_time + 100.0), None).unwrap();
    assert!(approx(&r["clipped"]["duration"], g.s.max_motion_time));
    g.stop(None).unwrap();
}

#[tokio::test]
async fn malformed_values_rejected_with_task_id() {
    let (g, _robot) = setup();
    for bad in [json!("fast"), Value::Null, json!(true), json!([0.1]), json!({"v": 0.1})] {
        let r = g.walk(&bad, &json!(0), &json!(0), &json!(1.0), None).unwrap();
        assert!(r["task_id"].as_str().is_some_and(|id| !id.is_empty()));
        assert_eq!(r["result"], "rejected");
        assert_eq!(r["reason"], "invalid argument: vx: not a number");
    }
}

#[test]
fn nan_and_infinity_rejected() {
    // JSON cannot carry these; the check is kept for any caller that can
    for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        assert_eq!(clamp_f64(bad, 0.0, 1.0, "x"), Err("x: not a finite number".to_string()));
    }
}

#[tokio::test]
async fn non_positive_duration_rejected() {
    let (g, _robot) = setup();
    for dur in [json!(0), json!(-1)] {
        let r = g.walk(&json!(0.1), &json!(0), &json!(0), &dur, None).unwrap();
        assert_eq!(r["result"], "rejected");
        assert_eq!(r["reason"], "invalid argument: duration: must be > 0");
    }
    let r = g.walk(&json!(0.1), &json!(0), &json!(0), &Value::Null, None).unwrap();
    assert_eq!(r["reason"], "invalid argument: duration: not a number");
}

#[tokio::test]
async fn unknown_policy_rejected() {
    let (g, _robot) = setup();
    // estop: the LLM never gets the hard stop
    for policy in [json!("fly"), json!("estop"), json!("dock"), Value::Null, json!(1)] {
        let r = g.switch_policy(&policy, None).unwrap();
        assert_eq!(r["result"], "rejected");
        assert_eq!(r["reason"], "invalid argument: policy: must be 'walk' or 'stand'");
    }
}

#[test]
fn clamp_direct() {
    assert_eq!(clamp(&json!(5), 0.0, 1.0, "x"), Ok((1.0, true)));
    assert_eq!(clamp(&json!(0.5), 0.0, 1.0, "x"), Ok((0.5, false)));
    assert_eq!(clamp(&json!(-2.5), -1.0, 1.0, "x"), Ok((-1.0, true)));
    assert!(clamp(&json!("1"), 0.0, 1.0, "x").is_err());
}

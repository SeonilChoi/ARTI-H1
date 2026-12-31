//! Task contract and safety rules with the fake robot.

use serde_json::{json, Value};

use super::{audit_records, gateway, settings, setup, sleep, FakeRobot};
use crate::audit::{AuditLog, REQUIRED_FIELDS};
use crate::gateway::{ConnectError, Gateway};
use crate::wire::{Mode, PolicyRequest, StopLevel, MAJOR};

use std::collections::HashSet;
use std::sync::Arc;

fn id(r: &Value) -> &str {
    r["task_id"].as_str().expect("task id")
}

fn walk(g: &Arc<Gateway>, vx: f64, wz: f64, duration: f64) -> Value {
    g.walk(&json!(vx), &json!(0), &json!(wz), &json!(duration), None).unwrap()
}

fn reason(r: &Value) -> &str {
    r["reason"].as_str().expect("reason")
}

#[tokio::test]
async fn walk_ends_standing_with_end_event() {
    let (g, robot) = setup();
    let r = walk(&g, 0.1, 0.0, 1.0);
    let end = g.wait_for_task(id(&r), Some(5.0)).await.unwrap();
    assert_eq!(end["status"], "ended");
    assert_eq!(end["result"], "succeeded");
    assert_eq!(end["source"], "llm");
    let m = robot.motion();
    assert_eq!(m.policy, PolicyRequest::Stand);
    assert_eq!(m.walk[0], 0.0);
}

#[tokio::test]
async fn same_request_id_same_task() {
    let (g, _robot) = setup();
    let zero = json!(0);
    let a = g.walk(&json!(0.1), &zero, &zero, &json!(1.0), Some("req-1")).unwrap();
    let b = g.walk(&json!(0.1), &zero, &zero, &json!(1.0), Some("req-1")).unwrap();
    assert_eq!(id(&a), id(&b));
    let r1 = g.walk(&json!("bad"), &zero, &zero, &json!(1.0), Some("req-2")).unwrap();
    let r2 = g.walk(&json!("bad"), &zero, &zero, &json!(1.0), Some("req-2")).unwrap();
    assert_eq!(id(&r1), id(&r2));
    assert_eq!(r1["result"], "rejected");
}

#[tokio::test]
async fn cancel_results() {
    let (g, _robot) = setup();
    assert_eq!(g.cancel("nope").unwrap()["cancel"], "unknown");
    let r = walk(&g, 0.1, 0.0, 5.0);
    sleep(0.02).await; // the task is running
    assert_eq!(g.cancel(id(&r)).unwrap()["cancel"], "accepted");
    let end = g.wait_for_task(id(&r), Some(5.0)).await.unwrap();
    assert_eq!(end["result"], "cancelled");
    assert_eq!(reason(&end), "cancelled by the LLM");
    assert_eq!(g.cancel(id(&r)).unwrap()["cancel"], "already_terminal");
}

#[tokio::test]
async fn cancel_before_the_task_started() {
    let (g, robot) = setup();
    let before = robot.motion_log().len();
    let r = walk(&g, 0.1, 0.0, 5.0);
    assert_eq!(g.cancel(id(&r)).unwrap()["cancel"], "accepted");
    let end = g.wait_for_task(id(&r), Some(5.0)).await.unwrap();
    assert_eq!(end["result"], "cancelled");
    assert_eq!(robot.motion_log().len(), before); // nothing was sent
}

#[tokio::test]
async fn wait_returns_running_at_max_wait() {
    let (g, _robot) = setup();
    let r = walk(&g, 0.1, 0.0, g.s.max_motion_time);
    let w = g.wait_for_task(id(&r), Some(0.05)).await.unwrap();
    assert_eq!(w["status"], "running");
    assert!(w["seq"].is_u64());
    g.stop(None).unwrap();
}

#[tokio::test]
async fn wait_timeout_capped() {
    let mut s = settings();
    s.max_wait = 0.05;
    let g = gateway(s, &FakeRobot::new());
    let r = walk(&g, 0.1, 0.0, g.s.max_motion_time);
    let w = g.wait_for_task(id(&r), Some(1000.0)).await.unwrap();
    assert_eq!(w["status"], "running");
    g.stop(None).unwrap();
}

#[tokio::test]
async fn wait_unknown_task() {
    let (g, _robot) = setup();
    assert_eq!(g.wait_for_task("missing", Some(0.01)).await.unwrap()["status"], "unknown");
}

#[tokio::test]
async fn new_moving_task_replaces_running() {
    let (g, _robot) = setup();
    let a = walk(&g, 0.1, 0.0, 5.0);
    let b = walk(&g, 0.0, 0.2, 1.0);
    let ea = g.wait_for_task(id(&a), Some(5.0)).await.unwrap();
    assert_eq!(ea["result"], "cancelled");
    assert!(reason(&ea).contains("replaced"));
    let eb = g.wait_for_task(id(&b), Some(5.0)).await.unwrap();
    assert_eq!(eb["result"], "succeeded");
}

#[tokio::test]
async fn stop_cancels_and_stands() {
    let (g, robot) = setup();
    let a = walk(&g, 0.1, 0.0, 5.0);
    sleep(0.02).await; // walking
    assert_eq!(robot.motion().policy, PolicyRequest::Walk);
    let s = g.stop(None).unwrap();
    assert_eq!(s["status"], "started");
    let ea = g.wait_for_task(id(&a), Some(5.0)).await.unwrap();
    let es = g.wait_for_task(id(&s), Some(5.0)).await.unwrap();
    assert_eq!(ea["result"], "cancelled");
    assert_eq!(reason(&ea), "stop requested");
    assert_eq!(es["result"], "succeeded");
    assert_eq!(reason(&es), "standing");
    let m = robot.motion();
    assert_eq!(m.policy, PolicyRequest::Stand);
    assert_eq!(m.walk[0], 0.0);
}

#[tokio::test]
async fn stop_is_accepted_during_an_emergency_stop() {
    let (g, robot) = setup();
    robot.set_stop(StopLevel::Emergency);
    let s = g.stop(None).unwrap();
    assert_eq!(s["status"], "started");
    let es = g.wait_for_task(id(&s), Some(5.0)).await.unwrap();
    assert_eq!(es["result"], "succeeded");
    assert_eq!(reason(&es), "robot in emergency stop");
}

#[tokio::test]
async fn emergency_stop_rejects_everything_and_nothing_moves() {
    let (g, robot) = setup();
    let a = walk(&g, 0.1, 0.0, 5.0);
    sleep(0.02).await;
    robot.set_stop(StopLevel::Emergency);
    let ea = g.wait_for_task(id(&a), Some(5.0)).await.unwrap();
    assert_eq!(ea["result"], "safety_stop");
    let n = robot.motion_log().len();
    let state = robot.motion();
    let zero = json!(0);
    for r in [
        walk(&g, 0.1, 0.0, 1.0),
        g.set_stand_pose(&json!(0.01), &zero, &zero, &zero, None).unwrap(),
        g.switch_policy(&json!("walk"), None).unwrap(),
    ] {
        assert_eq!(r["result"], "rejected");
        assert!(reason(&r).contains("emergency"));
    }
    g.stop(None).unwrap();
    sleep(0.05).await;
    assert_eq!(robot.motion(), state);
    assert!(robot.motion_log()[n..].iter().all(|m| m.walk[0] == 0.0));
}

#[tokio::test]
async fn protective_stop_rejects_moving_tools() {
    let (g, robot) = setup();
    robot.set_stop(StopLevel::Protective);
    let r = walk(&g, 0.1, 0.0, 1.0);
    assert_eq!(r["result"], "rejected");
    assert_eq!(reason(&r), "protective stop");
    assert_eq!(robot.motion_log().len(), 2); // the start and the stop, no motion
}

#[tokio::test]
async fn joystick_mode_wins() {
    let (g, robot) = setup();
    let a = walk(&g, 0.1, 0.0, 5.0);
    sleep(0.02).await;
    robot.set_mode(Mode::Joystick);
    let ea = g.wait_for_task(id(&a), Some(5.0)).await.unwrap();
    assert_eq!(ea["result"], "cancelled");
    let r = walk(&g, 0.1, 0.0, 1.0);
    assert_eq!(r["result"], "rejected");
    assert!(reason(&r).contains("joystick"));
}

#[tokio::test]
async fn rate_limit() {
    let mut s = settings();
    s.rate_calls = 3;
    let g = gateway(s, &FakeRobot::new());
    let zero = json!(0);
    let mut last = Value::Null;
    for _ in 0..4 {
        last = g.set_stand_pose(&zero, &zero, &zero, &zero, None).unwrap();
    }
    assert_eq!(last["result"], "rejected");
    assert_eq!(last["reason"], "rate limit");
    let say = g.say(&json!("hello"), None).await.unwrap();
    assert_eq!(say["reason"], "rate limit"); // speech counts too
    let stop = g.stop(None).unwrap(); // stopping is never rate limited
    assert_eq!(stop["status"], "started");
    assert_eq!(g.cancel(id(&stop)).unwrap()["task_id"], stop["task_id"]);
    assert_eq!(g.get_status().unwrap()["robot"], json!(g.s.robot_name));
}

#[tokio::test]
async fn moving_task_timeout() {
    let mut s = settings();
    s.max_motion_time = 0.05;
    s.motion_margin = 0.05;
    let g = gateway(s, &FakeRobot::hanging());
    let r = walk(&g, 0.1, 0.0, 1.0);
    let e = g.wait_for_task(id(&r), Some(5.0)).await.unwrap();
    assert_eq!(e["result"], "cancelled");
    assert!(reason(&e).contains("timeout"));
}

#[test]
fn major_version_mismatch_refuses() {
    let s = settings();
    let audit = AuditLog::new(&s.audit_dir, &s.model_id, "").unwrap();
    let g = Gateway::new(s, Arc::new(FakeRobot::with_major(MAJOR + 1)), audit).unwrap();
    assert!(matches!(g.connect(), Err(ConnectError::IncompatibleVersion(_))));
    assert_eq!(g.get_status().unwrap()["link"], "local_lost"); // never connected
}

#[tokio::test]
async fn end_event_exactly_once_and_seq_increases() {
    let (g, _robot) = setup();
    let r = walk(&g, 0.1, 0.0, 1.0);
    let e1 = g.wait_for_task(id(&r), Some(5.0)).await.unwrap();
    let e2 = g.wait_for_task(id(&r), Some(5.0)).await.unwrap();
    assert_eq!(e1, e2);
    assert!(e1["seq"].as_u64().unwrap() > r["seq"].as_u64().unwrap());
    let ends = audit_records(&g.s)
        .into_iter()
        .filter(|a| a["task_id"] == r["task_id"] && a["decision"] == "end")
        .count();
    assert_eq!(ends, 1);
}

#[tokio::test]
async fn get_status_fields() {
    let (g, _robot) = setup();
    let st = g.get_status().unwrap();
    let keys: Vec<&str> = st.as_object().unwrap().keys().map(String::as_str).collect();
    assert_eq!(keys, ["robot", "mode", "policy", "stop_level", "link", "battery_soc", "active_task", "seq"]);
    assert_eq!(st["mode"], "autonomous");
    assert_eq!(st["policy"], "stand");
    assert_eq!(st["stop_level"], "none");
    assert_eq!(st["link"], "ok");
    assert_eq!(st["active_task"], Value::Null);
    let r = walk(&g, 0.1, 0.0, 5.0);
    assert_eq!(g.get_status().unwrap()["active_task"], r["task_id"]);
    g.stop(None).unwrap();
}

#[tokio::test]
async fn every_call_is_audited() {
    let (g, _robot) = setup();
    walk(&g, 1.0, 0.0, 1.0);
    g.walk(&json!("x"), &json!(0), &json!(0), &json!(1.0), None).unwrap();
    g.say(&json!("hello"), None).await.unwrap();
    let s = g.stop(None).unwrap();
    g.wait_for_task(id(&s), Some(1.0)).await.unwrap();
    g.cancel("missing").unwrap();
    g.get_status().unwrap();
    sleep(0.05).await;
    let recs = audit_records(&g.s);
    let tools: HashSet<&str> = recs.iter().filter_map(|r| r["tool"].as_str()).collect();
    for tool in ["walk", "say", "stop", "wait_for_task", "cancel", "get_status"] {
        assert!(tools.contains(tool), "{tool} is not in the audit log");
    }
    for r in &recs {
        let fields: Vec<&str> = r.as_object().unwrap().keys().map(String::as_str).take(12).collect();
        assert_eq!(fields, REQUIRED_FIELDS);
        assert_eq!(r["source"], "llm");
        assert_eq!(r["model_id"], json!(g.s.model_id));
    }
    let decisions: HashSet<&str> = recs.iter().filter_map(|r| r["decision"].as_str()).collect();
    for decision in ["clipped", "rejected", "pass", "end"] {
        assert!(decisions.contains(decision), "no '{decision}' entry in the audit log");
    }
}

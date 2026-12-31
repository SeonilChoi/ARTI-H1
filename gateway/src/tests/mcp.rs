//! The MCP layer: tools are listed as before, and calls (even malformed ones) reach the gateway.

use serde_json::{json, Value};

use super::{gateway, settings, setup, FakeRobot};
use crate::config::Settings;
use crate::server::{descriptions, fmt_g, tooldefs_hash, Server};

const TOOLS: [&str; 8] =
    ["walk", "set_stand_pose", "switch_policy", "stop", "say", "wait_for_task", "cancel", "get_status"];

fn args(v: Value) -> serde_json::Map<String, Value> {
    v.as_object().expect("an object").clone()
}

/// Settings with the values the reference tool list below was made from.
fn reference_settings() -> Settings {
    let mut s = settings();
    s.limits.walk = [(-0.12, 0.15), (-0.068, 0.068), (-0.40, 0.40)];
    s.limits.stand = [(-0.03, 0.015), (-0.10, 0.10), (-0.15, 0.15), (-0.30, 0.30)];
    s.max_motion_time = 10.0;
    s.max_wait = 20.0;
    s.say_max_length = 200;
    s
}

#[test]
fn numbers_print_as_before() {
    for (x, text) in [
        (0.15, "0.15"), (-0.068, "-0.068"), (10.0, "10"), (20.0, "20"), (0.0, "0"), (0.4, "0.4"),
        (100000.0, "100000"), (1234567.0, "1.23457e+06"), (0.0001, "0.0001"), (0.00001, "1e-05"),
        (2.5, "2.5"), (0.1 + 0.2, "0.3"),
    ] {
        assert_eq!(fmt_g(x), text);
    }
}

#[test]
fn descriptions_and_hash_match_the_reference() {
    let d = descriptions(&reference_settings());
    assert_eq!(d.iter().map(|(name, _)| *name).collect::<Vec<_>>(), TOOLS);
    assert_eq!(
        d[0].1,
        "Walk with a velocity for a duration, then return to standing. Robot frame: vx forward m/s [-0.12, 0.15], \
         vy left m/s [-0.068, 0.068], wz turn left rad/s [-0.4, 0.4], duration s (0, 10]. A velocity left out is 0; \
         duration is required. Returns a task id."
    );
    assert_eq!(
        d[1].1,
        "Hold a standing trunk pose. dz height m [-0.03, 0.015], roll rad [-0.1, 0.1], pitch rad (nose down +) \
         [-0.15, 0.15], yaw rad [-0.3, 0.3]. Switches to the stand policy first if needed. Returns a task id."
    );
    assert_eq!(d[4].1, "Speak a short sentence (max 200 characters). Never state safety status.");
    assert_eq!(
        d[5].1,
        "Wait until a task ends or the timeout passes (max 20 s). Returns the end event, or status 'running' \
         with the current sequence number."
    );
    // the hash the audit log carried for these tool definitions
    assert_eq!(tooldefs_hash(&d), "077253f8ef58cdd6");
}

#[tokio::test]
async fn tool_list_matches_the_reference() {
    let server = Server::new(gateway(reference_settings(), &FakeRobot::new()));
    let names: Vec<&str> = server.tools().iter().map(|t| &*t.name).collect();
    assert_eq!(names, TOOLS);
    let schema = |name: &str| {
        let tool = server.tools().iter().find(|t| t.name == name).expect("tool");
        serde_json::to_string(tool.input_schema.as_ref()).unwrap()
    };
    assert_eq!(
        schema("walk"),
        r#"{"properties":{"vx":{"default":0.0,"title":"Vx","type":"number"},"vy":{"default":0.0,"title":"Vy","type":"number"},"wz":{"default":0.0,"title":"Wz","type":"number"},"duration":{"default":null,"title":"Duration","type":"number"}},"title":"walkArguments","type":"object"}"#
    );
    assert_eq!(
        schema("set_stand_pose"),
        r#"{"properties":{"dz":{"default":0.0,"title":"Dz","type":"number"},"roll":{"default":0.0,"title":"Roll","type":"number"},"pitch":{"default":0.0,"title":"Pitch","type":"number"},"yaw":{"default":0.0,"title":"Yaw","type":"number"}},"title":"set_stand_poseArguments","type":"object"}"#
    );
    assert_eq!(
        schema("switch_policy"),
        r#"{"properties":{"policy":{"default":null,"title":"Policy","type":"string"}},"title":"switch_policyArguments","type":"object"}"#
    );
    assert_eq!(schema("stop"), r#"{"properties":{},"title":"stopArguments","type":"object"}"#);
    assert_eq!(
        schema("say"),
        r#"{"properties":{"text":{"default":null,"title":"Text","type":"string"}},"title":"sayArguments","type":"object"}"#
    );
    assert_eq!(
        schema("wait_for_task"),
        r#"{"properties":{"task_id":{"title":"Task Id","type":"string"},"timeout":{"anyOf":[{"type":"number"},{"type":"null"}],"default":null,"title":"Timeout"}},"required":["task_id"],"title":"wait_for_taskArguments","type":"object"}"#
    );
    assert_eq!(
        schema("cancel"),
        r#"{"properties":{"task_id":{"title":"Task Id","type":"string"}},"required":["task_id"],"title":"cancelArguments","type":"object"}"#
    );
    assert_eq!(schema("get_status"), r#"{"properties":{},"title":"get_statusArguments","type":"object"}"#);
}

#[tokio::test]
async fn calls_reach_the_gateway() {
    let (g, _robot) = setup();
    let server = Server::new(g);
    let res = server.call("walk", args(json!({"vx": 9, "vy": 0, "wz": 0, "duration": 0.2}))).await.unwrap();
    assert_eq!(res["status"], "started");
    assert!(res["clipped"].get("vx").is_some());
    let end = server.call("wait_for_task", args(json!({"task_id": res["task_id"], "timeout": 5}))).await.unwrap();
    assert_eq!(end["result"], "succeeded");
    // a velocity left out is 0
    let turn = server.call("walk", args(json!({"wz": 0.1, "duration": 0.2}))).await.unwrap();
    assert_eq!(turn["status"], "started");
    assert_eq!(turn["sent"]["vx"], json!(0.0));
    // duration is required
    let none = server.call("walk", args(json!({"vx": 0.1}))).await.unwrap();
    assert_eq!(none["result"], "rejected");
    assert!(none["reason"].as_str().unwrap().contains("duration"));
    // a malformed call still gets a task id
    let bad = server.call("walk", args(json!({"vx": "fast"}))).await.unwrap();
    assert_eq!(bad["result"], "rejected");
    assert!(bad["task_id"].as_str().is_some_and(|id| !id.is_empty()));
    let stop = server.call("stop", args(json!({}))).await.unwrap();
    assert_eq!(stop["status"], "started");
    let status = server.call("get_status", args(json!({}))).await.unwrap();
    assert_eq!(status["link"], "ok");
}

#[tokio::test]
async fn arguments_wrapped_in_strings() {
    let (g, robot) = setup();
    let server = Server::new(g);
    // a string holding a JSON list, object or null is taken as that value, as before
    for text in ["[1, 2]", "{\"a\": 1}", "null"] {
        let r = server.call("say", args(json!({"text": text}))).await.unwrap();
        assert_eq!(r["reason"], "empty text");
    }
    // a string holding a number or true stays a sentence
    for text in ["12", "true"] {
        let r = server.call("say", args(json!({"text": text}))).await.unwrap();
        assert_eq!(r["result"], "succeeded");
    }
    assert_eq!(robot.spoken(), ["12", "true"]);
    // a number in a string is not a number for a moving tool
    let r = server.call("walk", args(json!({"vx": "0.1", "duration": 1}))).await.unwrap();
    assert_eq!(r["reason"], "invalid argument: vx: not a number");
    // the wait timeout takes a number in a string
    let w = server.call("wait_for_task", args(json!({"task_id": r["task_id"], "timeout": "5"}))).await.unwrap();
    assert_eq!(w["status"], "ended");
}

#[tokio::test]
async fn failed_calls() {
    let (g, _robot) = setup();
    let server = Server::new(g);
    assert_eq!(server.call("nope", args(json!({}))).await.unwrap_err(), "Unknown tool: nope");
    let e = server.call("cancel", args(json!({}))).await.unwrap_err();
    assert!(e.starts_with("Error executing tool cancel: task_id"));
    let e = server.call("wait_for_task", args(json!({"task_id": 5}))).await.unwrap_err();
    assert!(e.starts_with("Error executing tool wait_for_task: task_id"));
    let e = server.call("wait_for_task", args(json!({"task_id": "x", "timeout": "soon"}))).await.unwrap_err();
    assert!(e.starts_with("Error executing tool wait_for_task: timeout"));
}

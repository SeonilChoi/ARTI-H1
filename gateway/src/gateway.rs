//! Gateway core: tool handlers, task contract, checks and audit.
//!
//! Independent of MCP so it can be tested directly. server.rs wraps it as MCP tools.
//!
//! Task contract:
//! - The gateway makes a request id per tool call; the same request id returns the same task id.
//! - A rejected request still gets a task id and a `rejected` end event.
//! - Out-of-range numbers are clipped and the clipped values are returned; malformed arguments are rejected.
//! - The body runs one moving task at a time; a new moving task replaces the running one (`cancelled`).
//! - Stopping (`stop`, `cancel`) is always accepted, never rate limited.

use std::collections::{HashMap, VecDeque};
use std::fmt;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Instant;

use serde_json::{json, Map, Value};
use tokio::sync::{watch, Notify};

use crate::audit::{AuditLog, Entry};
use crate::checks::{clamp, SayChecker};
use crate::config::Settings;
use crate::robot::{secs, Outcome, Robot};
use crate::wire::{is_compatible, JoyCommand, PolicyRequest, TaskResult, MAJOR};

type Object = Map<String, Value>;

#[derive(Debug)]
pub enum ConnectError {
    /// The robot's message major version differs from the gateway's.
    IncompatibleVersion(String),
    Robot(String),
}

impl fmt::Display for ConnectError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ConnectError::IncompatibleVersion(m) | ConnectError::Robot(m) => f.write_str(m),
        }
    }
}

/// Why a moving command could not be built.
enum BuildError {
    /// Malformed argument: the request is rejected with a task id.
    Argument(String),
    /// Anything else: the tool call fails.
    Other(String),
}

type Built = (JoyCommand, Object, Object); // command, values sent, values clipped

struct Control {
    cancel_reason: String,
    halt_on_cancel: bool,
    cancelled: bool,
    runner_live: bool,
}

struct Task {
    task_id: String,
    tool: &'static str,
    request_id: String,
    end: watch::Sender<Option<Object>>, // the end event, set exactly once
    cancel: Notify,
    control: Mutex<Control>,
}

impl Task {
    fn end(&self) -> Option<Object> {
        self.end.borrow().clone()
    }
}

struct State {
    tasks: HashMap<String, Arc<Task>>,
    responses: HashMap<String, Value>, // request id -> first response
    active: Option<Arc<Task>>,         // moving task holding the body
    seq: u64,
    calls: VecDeque<Instant>,
    connected: bool,
}

pub struct Gateway {
    pub s: Settings,
    robot: Arc<dyn Robot>,
    audit: AuditLog,
    say_checker: SayChecker,
    state: Mutex<State>,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|p| p.into_inner())
}

fn short_id(prefix: &str) -> String {
    let hex = uuid::Uuid::new_v4().simple().to_string();
    format!("{prefix}-{}", &hex[..12])
}

fn new_rid() -> String {
    short_id("r")
}

fn ended(task: &Task) -> Value {
    let mut r = Object::new();
    r.insert("task_id".into(), json!(task.task_id));
    r.insert("status".into(), json!("ended"));
    r.extend(task.end().unwrap_or_default());
    Value::Object(r)
}

impl Gateway {
    pub fn new(settings: Settings, robot: Arc<dyn Robot>, audit: AuditLog) -> Result<Self, String> {
        let say_checker = SayChecker::new(settings.say_max_length, &settings.banned_words, &settings.safety_patterns)?;
        Ok(Gateway {
            s: settings,
            robot,
            audit,
            say_checker,
            state: Mutex::new(State {
                tasks: HashMap::new(),
                responses: HashMap::new(),
                active: None,
                seq: 0,
                calls: VecDeque::new(),
                connected: false,
            }),
        })
    }

    // --- connection ----------------------------------------------------------

    pub fn connect(&self) -> Result<(), ConnectError> {
        let hello = self.robot.hello().map_err(ConnectError::Robot)?;
        if !is_compatible(hello.major) {
            return Err(ConnectError::IncompatibleVersion(format!(
                "robot message major {} != gateway {MAJOR}",
                hello.major
            )));
        }
        lock(&self.state).connected = true;
        Ok(())
    }

    // --- tools ---------------------------------------------------------------

    pub fn walk(
        self: &Arc<Self>,
        vx: &Value,
        vy: &Value,
        wz: &Value,
        duration: &Value,
        request_id: Option<&str>,
    ) -> Result<Value, String> {
        let args = json!({"vx": vx, "vy": vy, "wz": wz, "duration": duration});
        let build = || -> Result<Built, BuildError> {
            let (mut sent, mut clipped) = (Object::new(), Object::new());
            let mut walk = [0.0; 3];
            for (i, (name, val)) in [("vx", vx), ("vy", vy), ("wz", wz)].into_iter().enumerate() {
                let (lo, hi) = self.s.limits.walk[i];
                let (v, was_clipped) = clamp(val, lo, hi, name).map_err(BuildError::Argument)?;
                walk[i] = v;
                sent.insert(name.into(), json!(v));
                if was_clipped {
                    clipped.insert(name.into(), json!(v));
                }
            }
            let (d, was_clipped) =
                clamp(duration, 0.0, self.s.max_motion_time, "duration").map_err(BuildError::Argument)?;
            sent.insert("duration".into(), json!(d));
            if d <= 0.0 {
                return Err(BuildError::Argument("duration: must be > 0".to_string()));
            }
            if was_clipped {
                clipped.insert("duration".into(), json!(d));
            }
            let cmd = JoyCommand::new(Some(PolicyRequest::Walk), walk, [0.0; 4], d).map_err(BuildError::Other)?;
            Ok((cmd, sent, clipped))
        };
        self.moving("walk", args, build, request_id)
    }

    pub fn set_stand_pose(
        self: &Arc<Self>,
        dz: &Value,
        roll: &Value,
        pitch: &Value,
        yaw: &Value,
        request_id: Option<&str>,
    ) -> Result<Value, String> {
        let args = json!({"dz": dz, "roll": roll, "pitch": pitch, "yaw": yaw});
        let build = || -> Result<Built, BuildError> {
            let (mut sent, mut clipped) = (Object::new(), Object::new());
            let mut stand = [0.0; 4];
            for (i, (name, val)) in [("dz", dz), ("roll", roll), ("pitch", pitch), ("yaw", yaw)].into_iter().enumerate() {
                let (lo, hi) = self.s.limits.stand[i];
                let (v, was_clipped) = clamp(val, lo, hi, name).map_err(BuildError::Argument)?;
                stand[i] = v;
                sent.insert(name.into(), json!(v));
                if was_clipped {
                    clipped.insert(name.into(), json!(v));
                }
            }
            let cmd = JoyCommand::new(Some(PolicyRequest::Stand), [0.0; 3], stand, self.s.pose_hold_time)
                .map_err(BuildError::Other)?;
            Ok((cmd, sent, clipped))
        };
        self.moving("set_stand_pose", args, build, request_id)
    }

    pub fn switch_policy(self: &Arc<Self>, policy: &Value, request_id: Option<&str>) -> Result<Value, String> {
        let args = json!({"policy": policy});
        let build = || -> Result<Built, BuildError> {
            // only walk and stand: the LLM never gets the hard stop or a reserved request
            let request = match policy.as_str() {
                Some("walk") => PolicyRequest::Walk,
                Some("stand") => PolicyRequest::Stand,
                _ => return Err(BuildError::Argument("policy: must be 'walk' or 'stand'".to_string())),
            };
            let cmd = JoyCommand::new(Some(request), [0.0; 3], [0.0; 4], self.s.max_motion_time)
                .map_err(BuildError::Other)?;
            let mut sent = Object::new();
            sent.insert("policy".into(), policy.clone());
            Ok((cmd, sent, Object::new()))
        };
        self.moving("switch_policy", args, build, request_id)
    }

    /// Always accepted, never rate limited.
    pub fn stop(self: &Arc<Self>, request_id: Option<&str>) -> Result<Value, String> {
        let rid = request_id.map(str::to_string).unwrap_or_else(new_rid);
        let mut st = lock(&self.state);
        if let Some(r) = st.responses.get(&rid) {
            return Ok(r.clone());
        }
        let task = self.new_task(&mut st, "stop", &rid);
        if let Some(active) = st.active.clone() {
            self.cancel_task(&mut st, &active, "stop requested", false); // the stop task halts
        }
        let resp = self.started(&mut st, &task, Object::new());
        let logged = self.log(Entry {
            tool: "stop",
            request_id: &rid,
            task_id: Some(task.task_id.as_str()),
            args_received: Some(json!({})),
            args_sent: Some(json!({})),
            decision: "pass",
            ..Default::default()
        });
        // the robot is halted even when the audit entry could not be written
        lock(&task.control).runner_live = true;
        tokio::spawn(self.clone().run_stop(task.clone()));
        logged?;
        st.responses.insert(rid, resp.clone());
        Ok(resp)
    }

    pub async fn say(&self, text: &Value, request_id: Option<&str>) -> Result<Value, String> {
        let rid = request_id.map(str::to_string).unwrap_or_else(new_rid);
        let args = json!({"text": text});
        let (task, sentence) = {
            let mut st = lock(&self.state);
            if let Some(r) = st.responses.get(&rid) {
                return Ok(r.clone());
            }
            let task = self.new_task(&mut st, "say", &rid);
            if !self.rate_ok(&mut st) {
                let resp = self.reject(&mut st, &task, args, "rate limit", None)?;
                st.responses.insert(rid, resp.clone());
                return Ok(resp);
            }
            let sentence = match self.say_checker.check(text) {
                Ok(s) => s.to_string(),
                Err(reason) => {
                    let resp = self.reject(&mut st, &task, args, &reason, None)?;
                    st.responses.insert(rid, resp.clone());
                    return Ok(resp);
                }
            };
            self.started(&mut st, &task, Object::new());
            (task, sentence)
        };
        self.robot.speak(sentence).await;
        let mut st = lock(&self.state);
        self.log(Entry {
            tool: "say",
            request_id: &rid,
            task_id: Some(task.task_id.as_str()),
            args_received: Some(args.clone()),
            args_sent: Some(args),
            decision: "pass",
            ..Default::default()
        })?;
        self.finish(&mut st, &task, Outcome::new(TaskResult::Succeeded, "spoken"));
        let resp = ended(&task);
        st.responses.insert(rid, resp.clone());
        Ok(resp)
    }

    pub async fn wait_for_task(&self, task_id: &str, timeout: Option<f64>) -> Result<Value, String> {
        let max = self.s.max_wait;
        let wait = match timeout {
            None => max,
            Some(t) => {
                // max(0, min(t, max_wait)); a NaN timeout waits 0 s
                let m = if max < t { max } else { t };
                if m > 0.0 { m } else { 0.0 }
            }
        };
        let task = lock(&self.state).tasks.get(task_id).cloned();
        let rid = new_rid();
        let entry = |decision: &'static str| Entry {
            tool: "wait_for_task",
            request_id: &rid,
            task_id: Some(task_id),
            args_received: Some(json!({"task_id": task_id, "timeout": timeout})),
            args_sent: Some(json!({"timeout": wait})),
            decision,
            ..Default::default()
        };
        let task = match task {
            Some(task) => task,
            None => {
                self.log(entry("unknown"))?;
                return Ok(json!({"task_id": task_id, "status": "unknown"}));
            }
        };
        self.log(entry("pass"))?;
        let mut ended_rx = task.end.subscribe();
        let _ = tokio::time::timeout(secs(wait), async {
            let _ = ended_rx.wait_for(|end| end.is_some()).await;
        })
        .await;
        if task.end().is_some() {
            return Ok(ended(&task));
        }
        let seq = lock(&self.state).seq;
        Ok(json!({"task_id": task_id, "status": "running", "seq": seq}))
    }

    pub fn cancel(&self, task_id: &str) -> Result<Value, String> {
        let mut st = lock(&self.state);
        let result = match st.tasks.get(task_id).cloned() {
            None => "unknown",
            Some(task) if task.end().is_some() => "already_terminal",
            Some(task) => {
                self.cancel_task(&mut st, &task, "cancelled by the LLM", true);
                "accepted"
            }
        };
        self.log(Entry {
            tool: "cancel",
            request_id: &new_rid(),
            task_id: Some(task_id),
            args_received: Some(json!({"task_id": task_id})),
            decision: result,
            ..Default::default()
        })?;
        Ok(json!({"task_id": task_id, "cancel": result}))
    }

    pub fn get_status(&self) -> Result<Value, String> {
        self.log(Entry {
            tool: "get_status",
            request_id: &new_rid(),
            args_received: Some(json!({})),
            decision: "pass",
            input_tags: &["robot_status"],
            ..Default::default()
        })?;
        let status = self.robot.status();
        let st = lock(&self.state);
        let link = if st.connected && self.robot.link_ok() { "ok" } else { "local_lost" };
        Ok(json!({
            "robot": self.s.robot_name,
            "mode": status.mode.as_str(),
            "policy": status.policy.as_str(),
            "stop_level": status.stop_level.as_str(),
            "link": link,
            "battery_soc": status.battery_soc,
            "active_task": st.active.as_ref().map(|t| t.task_id.clone()),
            "seq": st.seq,
        }))
    }

    // --- internals -----------------------------------------------------------

    fn moving(
        self: &Arc<Self>,
        tool: &'static str,
        args: Value,
        build: impl FnOnce() -> Result<Built, BuildError>,
        request_id: Option<&str>,
    ) -> Result<Value, String> {
        let rid = request_id.map(str::to_string).unwrap_or_else(new_rid);
        let mut st = lock(&self.state);
        if let Some(r) = st.responses.get(&rid) {
            return Ok(r.clone());
        }
        let task = self.new_task(&mut st, tool, &rid);
        let rejected = if !self.rate_ok(&mut st) {
            Err(("rate limit".to_string(), None))
        } else {
            match build() {
                Err(BuildError::Other(e)) => return Err(e),
                Err(BuildError::Argument(e)) => Err((format!("invalid argument: {e}"), None)),
                Ok((cmd, sent, clipped)) => match self.precheck() {
                    Some(blocked) => Err((blocked, Some(Value::Object(sent)))),
                    None => Ok((cmd, sent, clipped)),
                },
            }
        };
        let (cmd, sent, clipped) = match rejected {
            Ok(built) => built,
            Err((reason, sent)) => {
                let resp = self.reject(&mut st, &task, args, &reason, sent)?;
                st.responses.insert(rid, resp.clone());
                return Ok(resp);
            }
        };
        if let Some(active) = st.active.clone() {
            self.cancel_task(&mut st, &active, "replaced by a new request", false);
        }
        st.active = Some(task.clone());
        let decision = if clipped.is_empty() { "pass" } else { "clipped" };
        let mut extra = Object::new();
        extra.insert("sent".into(), Value::Object(sent.clone()));
        extra.insert("clipped".into(), Value::Object(clipped));
        let resp = self.started(&mut st, &task, extra);
        self.log(Entry {
            tool,
            request_id: &rid,
            task_id: Some(task.task_id.as_str()),
            args_received: Some(args),
            args_sent: Some(Value::Object(sent)),
            decision,
            ..Default::default()
        })?;
        lock(&task.control).runner_live = true;
        tokio::spawn(self.clone().run(task.clone(), cmd));
        st.responses.insert(rid, resp.clone());
        Ok(resp)
    }

    /// Why nothing may move now: a stop, or the joystick has the robot.
    fn precheck(&self) -> Option<String> {
        let status = self.robot.status();
        if status.stop_level.as_str() != "none" {
            return Some(format!("{} stop", status.stop_level.as_str()));
        }
        if status.mode.as_str() == "joystick" {
            return Some("joystick mode".to_string());
        }
        None
    }

    async fn run(self: Arc<Self>, task: Arc<Task>, cmd: JoyCommand) {
        // a runner cancelled before it started sends nothing
        let cancelled_early = {
            let c = lock(&task.control);
            if c.cancelled { Some(c.cancel_reason.clone()) } else { None }
        };
        let outcome = match cancelled_early {
            Some(reason) => Outcome::new(TaskResult::Cancelled, or_cancelled(reason)),
            None => {
                let limit = secs(self.s.max_motion_time + self.s.motion_margin);
                tokio::select! {
                    biased;
                    _ = task.cancel.notified() => {
                        let (halt, reason) = {
                            let c = lock(&task.control);
                            (c.halt_on_cancel, c.cancel_reason.clone())
                        };
                        if halt {
                            self.robot.halt().await;
                        }
                        Outcome::new(TaskResult::Cancelled, or_cancelled(reason))
                    }
                    done = tokio::time::timeout(limit, self.robot.execute(cmd)) => match done {
                        Ok(outcome) => outcome,
                        Err(_) => {
                            self.robot.halt().await;
                            Outcome::new(TaskResult::Cancelled, "timeout: max motion time")
                        }
                    },
                }
            }
        };
        let mut st = lock(&self.state);
        lock(&task.control).runner_live = false;
        self.finish(&mut st, &task, outcome);
    }

    /// Runs to the end once started: a cancel does not keep the halt from being sent.
    async fn run_stop(self: Arc<Self>, task: Arc<Task>) {
        self.robot.halt().await;
        let level = self.robot.status().stop_level;
        let reason = if level.as_str() == "none" {
            "standing".to_string()
        } else {
            format!("robot in {} stop", level.as_str())
        };
        let mut st = lock(&self.state);
        lock(&task.control).runner_live = false;
        self.finish(&mut st, &task, Outcome::new(TaskResult::Succeeded, reason));
    }

    fn cancel_task(&self, st: &mut State, task: &Arc<Task>, reason: &str, halt: bool) {
        let runner_live = {
            let mut c = lock(&task.control);
            c.cancel_reason = reason.to_string();
            c.halt_on_cancel = halt;
            c.cancelled = true;
            c.runner_live
        };
        if runner_live {
            task.cancel.notify_one();
        } else {
            self.finish(st, task, Outcome::new(TaskResult::Cancelled, reason));
        }
    }

    fn new_task(&self, st: &mut State, tool: &'static str, rid: &str) -> Arc<Task> {
        let task = Arc::new(Task {
            task_id: short_id("t"),
            tool,
            request_id: rid.to_string(),
            end: watch::Sender::new(None),
            cancel: Notify::new(),
            control: Mutex::new(Control {
                cancel_reason: String::new(),
                halt_on_cancel: true,
                cancelled: false,
                runner_live: false,
            }),
        });
        st.tasks.insert(task.task_id.clone(), task.clone());
        task
    }

    fn started(&self, st: &mut State, task: &Task, extra: Object) -> Value {
        st.seq += 1;
        let mut r = Object::new();
        r.insert("task_id".into(), json!(task.task_id));
        r.insert("status".into(), json!("started"));
        r.insert("seq".into(), json!(st.seq));
        r.extend(extra);
        Value::Object(r)
    }

    fn finish(&self, st: &mut State, task: &Arc<Task>, outcome: Outcome) {
        if task.end().is_some() {
            return; // an end event is sent exactly once
        }
        st.seq += 1;
        let mut end = Object::new();
        end.insert("result".into(), json!(outcome.result.as_str()));
        end.insert("reason".into(), json!(outcome.reason));
        end.insert("source".into(), json!("llm"));
        end.insert("seq".into(), json!(st.seq));
        if st.active.as_ref().is_some_and(|a| Arc::ptr_eq(a, task)) {
            st.active = None;
        }
        task.end.send_replace(Some(end));
        // the task has ended whether or not the entry could be written
        let _ = self.log(Entry {
            tool: task.tool,
            request_id: &task.request_id,
            task_id: Some(task.task_id.as_str()),
            decision: "end",
            reason: &outcome.reason,
            result: Some(outcome.result.as_str()),
            ..Default::default()
        });
    }

    fn reject(
        &self,
        st: &mut State,
        task: &Arc<Task>,
        args: Value,
        reason: &str,
        sent: Option<Value>,
    ) -> Result<Value, String> {
        self.log(Entry {
            tool: task.tool,
            request_id: &task.request_id,
            task_id: Some(task.task_id.as_str()),
            args_received: Some(args),
            args_sent: sent,
            decision: "rejected",
            reason,
            ..Default::default()
        })?;
        self.finish(st, task, Outcome::new(TaskResult::Rejected, reason));
        Ok(ended(task))
    }

    fn rate_ok(&self, st: &mut State) -> bool {
        let now = Instant::now();
        while st.calls.front().is_some_and(|t| now.duration_since(*t).as_secs_f64() > self.s.rate_window) {
            st.calls.pop_front();
        }
        if st.calls.len() >= self.s.rate_calls {
            return false;
        }
        st.calls.push_back(now);
        true
    }

    fn log(&self, entry: Entry) -> Result<(), String> {
        self.audit.write(entry).map_err(|e| format!("audit log: {e}"))
    }
}

fn or_cancelled(reason: String) -> String {
    if reason.is_empty() { "cancelled".to_string() } else { reason }
}

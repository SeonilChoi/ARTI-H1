//! Tests of the gateway without a network or a robot. They use a small in-process fake robot
//! that follows the controller's rules closely enough to test the gateway:
//! - Continuous values expire after `valid_for`; walking then returns to stand.
//! - Emergency / protective stop: nothing moves, running commands end with safety_stop.
//! - Joystick mode: commands from the gateway are rejected (the real joystick wins).

mod limits;
mod mcp;
mod say;
mod tasks;

use std::path::Path;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use serde_json::Value;
use tokio::sync::{oneshot, watch};

use crate::audit::AuditLog;
use crate::config::{load_settings, Settings, DEFAULT_CONFIG};
use crate::gateway::Gateway;
use crate::robot::{secs, BoxFut, Outcome, Robot, RobotStatus};
use crate::wire::{Hello, JoyCommand, Mode, PolicyRequest, StopLevel, TaskResult, MAJOR, MINOR};

const TIME_SCALE: f64 = 0.01; // the fake robot runs 100 times faster than the real one
const SWITCH_TIME: f64 = 0.5; // s, policy switch
const POSE_TIME: f64 = 0.5; // s, reach a stand pose

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|p| p.into_inner())
}

#[derive(Clone, Debug, PartialEq)]
pub struct Motion {
    pub policy: PolicyRequest,
    pub walk: [f64; 3],
    pub stand: [f64; 4],
}

struct FakeState {
    mode: Mode,
    stop_level: StopLevel,
    motion: Motion,
    spoken: Vec<String>,
    motion_log: Vec<Motion>,
    expiry: u64, // a pending expiry acts only while this is unchanged
}

struct Inner {
    major: u16,
    hang: bool,
    state: Mutex<FakeState>,
    interrupt: watch::Sender<Option<Outcome>>,
}

#[derive(Clone)]
pub struct FakeRobot(Arc<Inner>);

impl FakeRobot {
    pub fn new() -> Self {
        Self::build(MAJOR, false)
    }

    /// A robot with another message major version.
    pub fn with_major(major: u16) -> Self {
        Self::build(major, false)
    }

    /// A robot that never answers a command.
    pub fn hanging() -> Self {
        Self::build(MAJOR, true)
    }

    fn build(major: u16, hang: bool) -> Self {
        let motion = Motion { policy: PolicyRequest::Stand, walk: [0.0; 3], stand: [0.0; 4] };
        FakeRobot(Arc::new(Inner {
            major,
            hang,
            state: Mutex::new(FakeState {
                mode: Mode::Autonomous,
                stop_level: StopLevel::None,
                motion: motion.clone(),
                spoken: Vec::new(),
                motion_log: vec![motion],
                expiry: 0,
            }),
            interrupt: watch::Sender::new(None),
        }))
    }

    pub fn motion(&self) -> Motion {
        lock(&self.0.state).motion.clone()
    }

    pub fn motion_log(&self) -> Vec<Motion> {
        lock(&self.0.state).motion_log.clone()
    }

    pub fn spoken(&self) -> Vec<String> {
        lock(&self.0.state).spoken.clone()
    }

    // test hooks: what the controller / safety layer would do

    pub fn set_stop(&self, level: StopLevel) {
        {
            let mut s = lock(&self.0.state);
            s.stop_level = level;
            if level != StopLevel::None {
                s.expiry += 1;
                s.motion.walk = [0.0; 3];
            }
            let m = s.motion.clone();
            s.motion_log.push(m);
        }
        if level != StopLevel::None {
            let reason = if level == StopLevel::Emergency { "emergency stop" } else { "protective stop" };
            self.0.interrupt.send_replace(Some(Outcome::new(TaskResult::SafetyStop, reason)));
        }
    }

    pub fn set_mode(&self, mode: Mode) {
        {
            let mut s = lock(&self.0.state);
            s.mode = mode;
            if mode == Mode::Joystick {
                s.expiry += 1;
            }
            let m = s.motion.clone();
            s.motion_log.push(m);
        }
        if mode == Mode::Joystick {
            self.0.interrupt.send_replace(Some(Outcome::new(TaskResult::Cancelled, "mode change: joystick")));
        }
    }
}

fn interrupted(rx: &watch::Receiver<Option<Outcome>>) -> Outcome {
    let outcome = rx.borrow().clone();
    outcome.unwrap_or_else(|| Outcome::new(TaskResult::Cancelled, "interrupted"))
}

impl Inner {
    /// Change the motion. Nothing moves the robot during a stop or in joystick mode.
    fn set(&self, change: impl FnOnce(&mut Motion)) {
        let mut s = lock(&self.state);
        if s.stop_level != StopLevel::None || s.mode == Mode::Joystick {
            return;
        }
        change(&mut s.motion);
        let m = s.motion.clone();
        s.motion_log.push(m);
    }

    async fn sleep(&self, seconds: f64) {
        tokio::time::sleep(secs(seconds * TIME_SCALE)).await;
    }

    /// Sleep, unless a stop or a mode change ends the wait.
    async fn wait(&self, rx: &mut watch::Receiver<Option<Outcome>>, seconds: f64) -> Result<(), Outcome> {
        tokio::select! {
            _ = self.sleep(seconds) => Ok(()),
            _ = rx.changed() => Err(interrupted(rx)),
        }
    }

    fn cancel_expiry(&self) -> u64 {
        let mut s = lock(&self.state);
        s.expiry += 1;
        s.expiry
    }

    fn expiry_is(&self, expiry: u64) -> bool {
        lock(&self.state).expiry == expiry
    }

    async fn run(self: Arc<Self>, cmd: JoyCommand) -> Outcome {
        if self.hang {
            tokio::time::sleep(Duration::from_secs(100)).await;
        }
        let mut rx = self.interrupt.subscribe();
        let (req, switch) = {
            let s = lock(&self.state);
            if s.stop_level != StopLevel::None {
                return Outcome::new(TaskResult::Rejected, format!("{} stop", s.stop_level.as_str()));
            }
            if s.mode == Mode::Joystick {
                return Outcome::new(TaskResult::Rejected, "joystick mode");
            }
            let req = cmd.request.unwrap_or(s.motion.policy);
            (req, req != s.motion.policy)
        };
        if req != PolicyRequest::Walk && req != PolicyRequest::Stand {
            return Outcome::new(TaskResult::Rejected, format!("unsupported request: {}", req.as_str()));
        }
        let expiry = self.cancel_expiry();
        if switch {
            if let Err(outcome) = self.wait(&mut rx, SWITCH_TIME).await {
                return outcome;
            }
            self.set(|m| m.policy = req);
        }
        let me = self.clone();
        let valid_for = cmd.valid_for;
        if req == PolicyRequest::Walk {
            self.set(|m| m.walk = cmd.walk);
            let (stood, standing) = oneshot::channel::<()>();
            tokio::spawn(async move {
                me.sleep(valid_for).await;
                if !me.expiry_is(expiry) {
                    return;
                }
                me.set(|m| m.walk = [0.0; 3]);
                me.sleep(SWITCH_TIME).await;
                if !me.expiry_is(expiry) {
                    return;
                }
                me.set(|m| m.policy = PolicyRequest::Stand);
                let _ = stood.send(());
            });
            if cmd.walk == [0.0; 3] {
                return Outcome::new(TaskResult::Succeeded, "walk policy");
            }
            return tokio::select! {
                _ = standing => Outcome::new(TaskResult::Succeeded, "duration ended, standing"),
                _ = rx.changed() => interrupted(&rx),
            };
        }
        if let Err(outcome) = self.wait(&mut rx, POSE_TIME).await {
            return outcome;
        }
        self.set(|m| m.stand = cmd.stand);
        tokio::spawn(async move {
            me.sleep(valid_for).await;
            if me.expiry_is(expiry) {
                me.set(|m| m.stand = [0.0; 4]);
            }
        });
        Outcome::new(TaskResult::Succeeded, "stand pose reached")
    }

    /// Stop moving: zero velocity, back to stand. Never moves the robot during a stop.
    async fn halt(self: Arc<Self>) {
        self.cancel_expiry();
        let walking = {
            let s = lock(&self.state);
            if s.stop_level != StopLevel::None {
                return;
            }
            s.motion.policy == PolicyRequest::Walk
        };
        self.set(|m| m.walk = [0.0; 3]);
        if walking {
            self.sleep(SWITCH_TIME).await;
            self.set(|m| m.policy = PolicyRequest::Stand);
        }
    }
}

impl Robot for FakeRobot {
    fn hello(&self) -> Result<Hello, String> {
        Ok(Hello { major: self.0.major, minor: MINOR })
    }

    fn status(&self) -> RobotStatus {
        let s = lock(&self.0.state);
        RobotStatus { mode: s.mode, policy: s.motion.policy, stop_level: s.stop_level, battery_soc: Some(0.8) }
    }

    fn execute(&self, cmd: JoyCommand) -> BoxFut<'_, Outcome> {
        Box::pin(self.0.clone().run(cmd))
    }

    fn halt(&self) -> BoxFut<'_, ()> {
        Box::pin(self.0.clone().halt())
    }

    fn speak(&self, text: String) -> BoxFut<'_, ()> {
        Box::pin(async move { lock(&self.0.state).spoken.push(text) })
    }
}

static DIRS: AtomicU32 = AtomicU32::new(0);

/// The shipped settings, with the audit log in a fresh temporary folder.
pub fn settings() -> Settings {
    let mut s = load_settings(Path::new(DEFAULT_CONFIG)).expect("config/gateway.yaml loads");
    let n = DIRS.fetch_add(1, Ordering::Relaxed);
    s.audit_dir = std::env::temp_dir().join(format!("gateway-test-{}-{n}", std::process::id()));
    s
}

pub fn gateway(s: Settings, robot: &FakeRobot) -> Arc<Gateway> {
    let audit = AuditLog::new(&s.audit_dir, &s.model_id, "").expect("audit dir");
    let g = Arc::new(Gateway::new(s, Arc::new(robot.clone()), audit).expect("gateway"));
    g.connect().expect("connect");
    g
}

/// A gateway on the shipped settings with a fresh fake robot.
pub fn setup() -> (Arc<Gateway>, FakeRobot) {
    let robot = FakeRobot::new();
    (gateway(settings(), &robot), robot)
}

pub fn audit_records(s: &Settings) -> Vec<Value> {
    let mut out = Vec::new();
    for entry in std::fs::read_dir(&s.audit_dir).expect("audit dir").flatten() {
        let text = std::fs::read_to_string(entry.path()).expect("audit file");
        out.extend(text.lines().map(|l| serde_json::from_str::<Value>(l).expect("one JSON object per line")));
    }
    out
}

pub async fn sleep(seconds: f64) {
    tokio::time::sleep(secs(seconds)).await;
}

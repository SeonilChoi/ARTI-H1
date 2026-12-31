//! Robot adapter over I3 on Zenoh (the simulated robot, or the robot's Zenoh-ROS 2 bridge).
//!
//! The gateway sends joystick-format commands and its heartbeat, and follows the robot status to
//! decide when a task ends. Only the address changes between the simulator and the robot.

use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use serde_json::json;
use tokio::sync::Notify;
use zenoh::pubsub::Publisher;
use zenoh::sample::Sample;
use zenoh::{Session, Wait};

use crate::config::LinkSettings;
use crate::robot::{secs, BoxFut, Outcome, Robot, RobotStatus};
use crate::wire::{self, Hello, JoyCommand, Mode, PolicyRequest, RobotStatusMsg, StopLevel, TaskResult};

const WALK: u8 = 1; // JoyCommand REQUEST_WALK
const STAND: u8 = 2; // JoyCommand REQUEST_STAND

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|p| p.into_inner())
}

// Written by the Zenoh callbacks (Zenoh threads), read by the tasks.
struct Shared {
    status: Mutex<Option<(RobotStatusMsg, Instant)>>,
    changed: Notify,
}

struct Counters {
    last_seq: u32, // continues after the robot's last_command_seq, so a restarted gateway is not taken as acked
    spoken: u32,
    heartbeat_started: bool,
}

pub struct ZenohRobot {
    link: LinkSettings,
    _session: Session,
    pub_cmd: Publisher<'static>,
    pub_hb: Arc<Publisher<'static>>,
    pub_speech: Publisher<'static>,
    shared: Arc<Shared>,
    counters: Mutex<Counters>,
}

fn put(publisher: &Publisher<'static>, bytes: Vec<u8>) {
    if let Err(e) = publisher.put(bytes).wait() {
        eprintln!("gateway: zenoh put failed: {e}");
    }
}

impl ZenohRobot {
    /// Open the link. Call before the async runtime starts: opening blocks.
    pub fn open(link: LinkSettings) -> Result<Self, String> {
        // peer mode, no multicast scouting, one endpoint
        let cfg = json!({
            "mode": "peer",
            "scouting": {"multicast": {"enabled": false}},
            "connect": {"endpoints": [link.connect]},
        });
        let config = zenoh::Config::from_json5(&cfg.to_string()).map_err(|e| format!("zenoh config: {e}"))?;
        let session = zenoh::open(config).wait().map_err(|e| format!("zenoh open {}: {e}", link.connect))?;
        let declare = |key: &'static str| {
            session.declare_publisher(key).wait().map_err(|e| format!("zenoh publisher {key}: {e}"))
        };
        let pub_cmd = declare(wire::KEY_JOY_COMMAND)?;
        let pub_hb = Arc::new(declare(wire::KEY_GATEWAY_HEARTBEAT)?);
        let pub_speech = declare(wire::KEY_SPEECH)?;

        let shared = Arc::new(Shared { status: Mutex::new(None), changed: Notify::new() });
        let s = shared.clone();
        session
            .declare_subscriber(wire::KEY_ROBOT_STATUS)
            .callback(move |sample: Sample| {
                // a message that does not decode is ignored
                if let Some(st) = RobotStatusMsg::from_cdr(&sample.payload().to_bytes()) {
                    *lock(&s.status) = Some((st, Instant::now()));
                    s.changed.notify_waiters();
                }
            })
            .background()
            .wait()
            .map_err(|e| format!("zenoh subscriber {}: {e}", wire::KEY_ROBOT_STATUS))?;
        let s = shared.clone();
        session
            .declare_subscriber(wire::KEY_POLICY_SWITCHED)
            .callback(move |sample: Sample| {
                if wire::policy_switched_ok(&sample.payload().to_bytes()) {
                    s.changed.notify_waiters();
                }
            })
            .background()
            .wait()
            .map_err(|e| format!("zenoh subscriber {}: {e}", wire::KEY_POLICY_SWITCHED))?;

        Ok(ZenohRobot {
            link,
            _session: session,
            pub_cmd,
            pub_hb,
            pub_speech,
            shared,
            counters: Mutex::new(Counters { last_seq: 0, spoken: 0, heartbeat_started: false }),
        })
    }

    /// The last status, with whether it is older than the status timeout.
    fn last(&self) -> Option<(RobotStatusMsg, bool)> {
        let (st, t) = (*lock(&self.shared.status))?;
        Some((st, t.elapsed().as_secs_f64() > self.link.status_timeout))
    }

    /// The last status when the link is alive.
    fn fresh(&self) -> Option<RobotStatusMsg> {
        match self.last() {
            Some((st, false)) => Some(st),
            _ => None,
        }
    }

    /// Start the heartbeat at the first command. It runs on the async runtime on purpose:
    /// a hung gateway stops its heartbeat (robot watchdog).
    fn ensure_heartbeat(&self) {
        {
            let mut c = lock(&self.counters);
            if c.heartbeat_started {
                return;
            }
            c.heartbeat_started = true;
        }
        // one heartbeat before the first command: the robot clears its watchdog when it takes a command and
        // would trip it again at once if this gateway's heartbeat had not arrived yet
        put(&self.pub_hb, wire::heartbeat_cdr(wire::HEARTBEAT_COMPONENT, 0, wire::now()));
        let publisher = self.pub_hb.clone();
        let period = secs(self.link.heartbeat_period);
        tokio::spawn(async move {
            let mut n: u32 = 1;
            loop {
                put(&publisher, wire::heartbeat_cdr(wire::HEARTBEAT_COMPONENT, n, wire::now()));
                tokio::time::sleep(period).await;
                n = n.wrapping_add(1);
            }
        });
    }

    fn send(&self, cmd: &JoyCommand) -> u32 {
        let robot_seq = (*lock(&self.shared.status)).map(|(st, _)| st.last_command_seq).unwrap_or(0);
        let mut c = lock(&self.counters);
        c.last_seq = c.last_seq.max(robot_seq).wrapping_add(1);
        put(&self.pub_cmd, cmd.to_cdr(c.last_seq));
        c.last_seq
    }

    /// None when `done` holds; otherwise the outcome that ended the wait.
    async fn until(
        &self,
        done: impl Fn(&RobotStatusMsg) -> bool + Send,
        timeout: f64,
        why: &str,
        seq: Option<u32>,
        acked: bool,
    ) -> Option<Outcome> {
        let start = Instant::now();
        loop {
            // created before the status is read, so a change in between still wakes the wait
            let changed = self.shared.changed.notified();
            let s = match self.fresh() {
                Some(s) => s,
                None => return Some(Outcome::new(TaskResult::Cancelled, "robot link lost")),
            };
            if let Some(out) = interrupt(&s, seq, acked) {
                return Some(out);
            }
            if done(&s) {
                return None;
            }
            let left = timeout - start.elapsed().as_secs_f64();
            if left <= 0.0 {
                return Some(Outcome::new(TaskResult::Cancelled, format!("timeout: {why}")));
            }
            let _ = tokio::time::timeout(secs(left.min(self.link.status_timeout)), changed).await;
        }
    }

    async fn run(&self, cmd: JoyCommand) -> Outcome {
        self.ensure_heartbeat();
        let st = match self.fresh() {
            Some(st) => st,
            None => return Outcome::new(TaskResult::Rejected, "robot link lost"),
        };
        let req = cmd.request.map(PolicyRequest::code).unwrap_or(st.policy);
        let seq = self.send(&cmd);
        let t0 = Instant::now();
        let link = &self.link;

        // 1. the robot takes the command
        let taken = move |s: &RobotStatusMsg| s.last_command_seq >= seq;
        if let Some(out) = self.until(taken, link.ack_timeout, "robot did not take the command", None, false).await {
            return out;
        }
        // 2. policy switch
        if req != st.policy || st.switching {
            let switched = move |s: &RobotStatusMsg| s.policy == req && !s.switching;
            if let Some(out) = self.until(switched, link.switch_timeout, "policy switch timeout", Some(seq), true).await {
                return out;
            }
        }
        // 3. task goal
        if req == WALK {
            if cmd.walk == [0.0; 3] {
                return Outcome::new(TaskResult::Succeeded, "walk policy");
            }
            let valid_for = cmd.valid_for;
            let standing = move |s: &RobotStatusMsg| {
                t0.elapsed().as_secs_f64() >= valid_for && s.policy == STAND && !s.switching
            };
            let limit = valid_for + link.switch_timeout;
            return match self.until(standing, limit, "did not return to stand", Some(seq), true).await {
                Some(out) => out,
                None => Outcome::new(TaskResult::Succeeded, "duration ended, standing"),
            };
        }
        let settled = |s: &RobotStatusMsg| s.pose_settled;
        match self.until(settled, link.switch_timeout, "stand pose not reached", Some(seq), true).await {
            Some(out) => out,
            None => Outcome::new(TaskResult::Succeeded, "stand pose reached"),
        }
    }
}

/// What ends a wait early: a stop, a fall, the joystick, the robot's watchdog or another command.
fn interrupt(s: &RobotStatusMsg, seq: Option<u32>, acked: bool) -> Option<Outcome> {
    if s.stop_level != wire::STOP_NONE {
        let reason = if s.stop_level == wire::STOP_EMERGENCY { "emergency stop" } else { "protective stop" };
        return Some(Outcome::new(TaskResult::SafetyStop, reason));
    }
    if s.fallen {
        return Some(Outcome::new(TaskResult::SafetyStop, "fall"));
    }
    if s.mode == wire::MODE_JOYSTICK {
        return Some(Outcome::new(TaskResult::Cancelled, "mode change: joystick"));
    }
    // before the ack the flag may be left over; taking a command clears it
    if s.watchdog_tripped && acked {
        return Some(Outcome::new(TaskResult::Cancelled, "robot watchdog: gateway heartbeat lost"));
    }
    if seq.is_some_and(|seq| s.last_command_seq > seq) {
        return Some(Outcome::new(TaskResult::Cancelled, "replaced by another command"));
    }
    None
}

impl Robot for ZenohRobot {
    fn hello(&self) -> Result<Hello, String> {
        let end = Instant::now() + secs(self.link.connect_timeout).min(Duration::from_secs(86400));
        while lock(&self.shared.status).is_none() && Instant::now() < end {
            std::thread::sleep(Duration::from_millis(20));
        }
        match *lock(&self.shared.status) {
            Some((st, _)) => Ok(Hello { major: st.major, minor: st.minor }),
            None => Err(format!("no robot status on {}", self.link.connect)),
        }
    }

    fn status(&self) -> RobotStatus {
        let st = match self.fresh() {
            Some(st) => st,
            None => {
                return RobotStatus {
                    mode: Mode::Autonomous,
                    policy: PolicyRequest::Stand,
                    stop_level: StopLevel::None,
                    battery_soc: None,
                }
            }
        };
        RobotStatus {
            // unknown mode: treat as autonomous
            mode: if st.mode == wire::MODE_JOYSTICK { Mode::Joystick } else { Mode::Autonomous },
            policy: PolicyRequest::from_code(st.policy).unwrap_or(PolicyRequest::Stand),
            // unknown stop level: safe side
            stop_level: match st.stop_level {
                0 => StopLevel::None,
                1 => StopLevel::Protective,
                _ => StopLevel::Emergency,
            },
            battery_soc: if st.battery_soc >= 0.0 { Some(st.battery_soc) } else { None },
        }
    }

    fn link_ok(&self) -> bool {
        self.fresh().is_some()
    }

    fn execute(&self, cmd: JoyCommand) -> BoxFut<'_, Outcome> {
        Box::pin(self.run(cmd))
    }

    fn halt(&self) -> BoxFut<'_, ()> {
        Box::pin(async move {
            self.ensure_heartbeat();
            if let Ok(cmd) = JoyCommand::new(Some(PolicyRequest::Stand), [0.0; 3], [0.0; 4], 1.0) {
                self.send(&cmd);
            }
        })
    }

    /// Send the checked sentence to the robot's speaker. Nothing answers: with no speaker on the link it is lost.
    fn speak(&self, text: String) -> BoxFut<'_, ()> {
        Box::pin(async move {
            let seq = {
                let mut c = lock(&self.counters);
                c.spoken = c.spoken.wrapping_add(1);
                c.spoken
            };
            put(&self.pub_speech, wire::speech_cdr(&text, seq, wire::now()));
        })
    }
}

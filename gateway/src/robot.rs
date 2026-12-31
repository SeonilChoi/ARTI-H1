//! Robot side of the gateway: the adapter interface and its shared types (robot_zenoh.rs implements it).

use std::future::Future;
use std::pin::Pin;
use std::time::Duration;

use crate::wire::{Hello, JoyCommand, Mode, PolicyRequest, StopLevel, TaskResult};

pub type BoxFut<'a, T> = Pin<Box<dyn Future<Output = T> + Send + 'a>>;

#[derive(Clone, Debug, PartialEq)]
pub struct Outcome {
    pub result: TaskResult,
    pub reason: String,
}

impl Outcome {
    pub fn new(result: TaskResult, reason: impl Into<String>) -> Self {
        Outcome { result, reason: reason.into() }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct RobotStatus {
    pub mode: Mode,
    pub policy: PolicyRequest,
    pub stop_level: StopLevel,
    pub battery_soc: Option<f64>,
}

pub trait Robot: Send + Sync {
    /// Wait for the robot and return its message version.
    fn hello(&self) -> Result<Hello, String>;
    fn status(&self) -> RobotStatus;
    fn link_ok(&self) -> bool {
        true
    }
    fn execute(&self, cmd: JoyCommand) -> BoxFut<'_, Outcome>;
    fn halt(&self) -> BoxFut<'_, ()>;
    fn speak(&self, text: String) -> BoxFut<'_, ()>;
}

/// Seconds as a duration: zero for negative or NaN, the longest duration when too large.
pub fn secs(s: f64) -> Duration {
    if s.is_nan() || s <= 0.0 {
        Duration::ZERO
    } else {
        Duration::try_from_secs_f64(s).unwrap_or(Duration::MAX)
    }
}

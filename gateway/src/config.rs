//! Gateway settings and robot limits.
//!
//! Limits come from the robot's own config file, read only.

use std::path::{Path, PathBuf};

use serde::Deserialize;

/// config/gateway.yaml next to the sources this binary was built from.
pub const DEFAULT_CONFIG: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/config/gateway.yaml");

#[derive(Clone, Debug, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct LinkSettings {
    pub connect: String,
    pub heartbeat_period: f64,
    pub status_timeout: f64,  // s without robot status = link lost
    pub ack_timeout: f64,     // s for the robot to take a command
    pub switch_timeout: f64,  // s for a policy switch
    pub connect_timeout: f64,
}

impl Default for LinkSettings {
    fn default() -> Self {
        LinkSettings {
            connect: "tcp/127.0.0.1:7447".to_string(),
            heartbeat_period: 0.1,
            status_timeout: 0.5,
            ack_timeout: 0.5,
            switch_timeout: 3.0,
            connect_timeout: 5.0,
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Limits {
    pub walk: [(f64, f64); 3],  // vx, vy, wz
    pub stand: [(f64, f64); 4], // dz, roll, pitch, yaw
}

#[derive(Clone, Debug)]
pub struct Settings {
    pub robot_name: String,
    pub robot_kind: String,
    pub robot_link: LinkSettings,
    pub limits: Limits,
    pub model_id: String,
    pub max_motion_time: f64,
    pub max_wait: f64,
    pub pose_hold_time: f64,
    pub motion_margin: f64,
    pub rate_calls: usize,
    pub rate_window: f64,
    pub say_max_length: usize,
    pub banned_words: Vec<String>,
    pub safety_patterns: Vec<String>,
    pub audit_dir: PathBuf,
}

#[derive(Deserialize)]
struct Raw {
    robot: RawRobot,
    session: RawSession,
    tasks: RawTasks,
    rate_limit: RawRate,
    say: RawSay,
    audit: RawAudit,
}

#[derive(Deserialize)]
struct RawRobot {
    name: String,
    #[serde(default = "default_kind")]
    kind: String,
    #[serde(default)]
    link: Option<LinkSettings>,
    config_file: String,
    walk_range_key: String,
    stand_range_key: String,
}

fn default_kind() -> String {
    "zenoh".to_string()
}

#[derive(Deserialize)]
struct RawSession {
    model_id: String,
}

#[derive(Deserialize)]
struct RawTasks {
    max_motion_time: f64,
    max_wait: f64,
    pose_hold_time: f64,
    #[serde(default = "default_margin")]
    motion_margin: f64,
}

fn default_margin() -> f64 {
    5.0
}

#[derive(Deserialize)]
struct RawRate {
    calls: usize,
    window: f64,
}

#[derive(Deserialize)]
struct RawSay {
    max_length: usize,
    #[serde(default)]
    banned_words_file: Option<String>,
    #[serde(default)]
    safety_patterns_file: Option<String>,
}

#[derive(Deserialize)]
struct RawAudit {
    dir: String,
}

fn dig<'a>(data: &'a serde_yaml::Value, dotted: &str) -> Result<&'a serde_yaml::Value, String> {
    let mut node = data;
    for part in dotted.split('.') {
        node = node.get(part).ok_or_else(|| format!("robot config has no '{dotted}'"))?;
    }
    Ok(node)
}

fn number(v: &serde_yaml::Value) -> Option<f64> {
    match v {
        serde_yaml::Value::Number(n) => n.as_f64(),
        serde_yaml::Value::String(s) => s.trim().parse().ok(),
        _ => None,
    }
}

fn ranges<const N: usize>(value: &serde_yaml::Value, key: &str) -> Result<[(f64, f64); N], String> {
    let shape = || format!("'{key}' must be a list of {N} [min, max] pairs");
    let list = value.as_sequence().filter(|l| l.len() == N).ok_or_else(shape)?;
    let mut out = [(0.0, 0.0); N];
    for (i, pair) in list.iter().enumerate() {
        let pair = pair.as_sequence().filter(|p| p.len() >= 2).ok_or_else(shape)?;
        let lo = number(&pair[0]).ok_or_else(shape)?;
        let hi = number(&pair[1]).ok_or_else(shape)?;
        if !(lo <= 0.0 && 0.0 <= hi) {
            return Err(format!("'{key}' range [{lo}, {hi}] must contain 0"));
        }
        out[i] = (lo, hi);
    }
    Ok(out)
}

fn load_limits(robot: &RawRobot, base: &Path) -> Result<Limits, String> {
    let path = base.join(&robot.config_file);
    let text = std::fs::read_to_string(&path).map_err(|e| format!("robot config {}: {e}", path.display()))?;
    let data: serde_yaml::Value =
        serde_yaml::from_str(&text).map_err(|e| format!("robot config {}: {e}", path.display()))?;
    Ok(Limits {
        walk: ranges(dig(&data, &robot.walk_range_key)?, &robot.walk_range_key)?,
        stand: ranges(dig(&data, &robot.stand_range_key)?, &robot.stand_range_key)?,
    })
}

/// Plain text word list: one entry per line, '#' starts a comment line.
fn lines(base: &Path, rel: Option<&str>) -> Result<Vec<String>, String> {
    let rel = match rel {
        Some(r) if !r.is_empty() => r,
        _ => return Ok(Vec::new()),
    };
    let path = base.join(rel);
    let text = std::fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    Ok(text.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with('#')).map(String::from).collect())
}

pub fn load_settings(path: &Path) -> Result<Settings, String> {
    let path = std::path::absolute(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let text = std::fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    let raw: Raw = serde_yaml::from_str(&text).map_err(|e| format!("{}: {e}", path.display()))?;
    let base = path.parent().unwrap_or(Path::new("."));
    if raw.tasks.max_wait <= 0.0 || raw.tasks.max_motion_time <= 0.0 {
        return Err("max_wait and max_motion_time must be positive".to_string());
    }
    Ok(Settings {
        robot_name: raw.robot.name.clone(),
        robot_kind: raw.robot.kind.clone(),
        robot_link: raw.robot.link.clone().unwrap_or_default(),
        limits: load_limits(&raw.robot, base)?,
        model_id: raw.session.model_id,
        max_motion_time: raw.tasks.max_motion_time,
        max_wait: raw.tasks.max_wait,
        pose_hold_time: raw.tasks.pose_hold_time,
        motion_margin: raw.tasks.motion_margin,
        rate_calls: raw.rate_limit.calls,
        rate_window: raw.rate_limit.window,
        say_max_length: raw.say.max_length,
        banned_words: lines(base, raw.say.banned_words_file.as_deref())?,
        safety_patterns: lines(base, raw.say.safety_patterns_file.as_deref())?,
        audit_dir: base.join(&raw.audit.dir),
    })
}

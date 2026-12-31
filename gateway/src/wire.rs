//! Messages on the robot link (I3) and their CDR encoding.
//!
//! The robot's Zenoh-ROS 2 bridge maps the key `humanoid/<topic>` to the ROS 2 topic
//! `/humanoid/<topic>` with the same CDR bytes, so field order and types must match the .msg
//! files of the interfaces package (type names there: `humanoid_interfaces::msg::dds_::<Name>_`;
//! Zenoh does not carry them). Layout: 4-byte encapsulation header, then plain CDR, little
//! endian, aligned from the end of the header.

use std::time::{SystemTime, UNIX_EPOCH};

// Message definition version. Peers connect only when the major versions match.
pub const MAJOR: u16 = 1;
pub const MINOR: u16 = 1;

pub fn is_compatible(remote_major: u16) -> bool {
    remote_major == MAJOR
}

// Zenoh keys (= ROS 2 topics without the leading slash).
pub const KEY_JOY_COMMAND: &str = "humanoid/joy_command";
pub const KEY_GATEWAY_HEARTBEAT: &str = "humanoid/gateway_heartbeat";
pub const KEY_ROBOT_STATUS: &str = "humanoid/robot_status";
pub const KEY_POLICY_SWITCHED: &str = "humanoid/policy_switched";
pub const KEY_SPEECH: &str = "humanoid/speech";

/// Component name in the gateway heartbeat.
pub const HEARTBEAT_COMPONENT: &str = "humanoid_llm_gateway";

/// JoyCommand / Speech `source` value of the gateway.
pub const SOURCE_GATEWAY: u8 = 2;
/// JoyCommand `request` value for "no request".
pub const REQUEST_NONE: u8 = 0;

pub const MODE_JOYSTICK: u8 = 1;
pub const STOP_NONE: u8 = 0;
pub const STOP_EMERGENCY: u8 = 2;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TaskResult {
    Succeeded,
    Cancelled,
    Rejected,
    SafetyStop,
}

impl TaskResult {
    pub fn as_str(self) -> &'static str {
        match self {
            TaskResult::Succeeded => "succeeded",
            TaskResult::Cancelled => "cancelled",
            TaskResult::Rejected => "rejected",
            TaskResult::SafetyStop => "safety_stop",
        }
    }
}

/// Discrete policy / posture request. The gateway only ever sends walk and stand.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PolicyRequest {
    Walk,
    Stand,
    Estop,
    Dock,
    Undock,
    Rest,
    Lowest,
}

impl PolicyRequest {
    pub fn as_str(self) -> &'static str {
        match self {
            PolicyRequest::Walk => "walk",
            PolicyRequest::Stand => "stand",
            PolicyRequest::Estop => "estop",
            PolicyRequest::Dock => "dock",
            PolicyRequest::Undock => "undock",
            PolicyRequest::Rest => "rest",
            PolicyRequest::Lowest => "lowest",
        }
    }

    pub fn code(self) -> u8 {
        match self {
            PolicyRequest::Walk => 1,
            PolicyRequest::Stand => 2,
            PolicyRequest::Estop => 3,
            PolicyRequest::Dock => 4,
            PolicyRequest::Undock => 5,
            PolicyRequest::Rest => 6,
            PolicyRequest::Lowest => 7,
        }
    }

    pub fn from_code(code: u8) -> Option<Self> {
        Some(match code {
            1 => PolicyRequest::Walk,
            2 => PolicyRequest::Stand,
            3 => PolicyRequest::Estop,
            4 => PolicyRequest::Dock,
            5 => PolicyRequest::Undock,
            6 => PolicyRequest::Rest,
            7 => PolicyRequest::Lowest,
            _ => return None,
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Autonomous,
    Joystick,
}

impl Mode {
    pub fn as_str(self) -> &'static str {
        match self {
            Mode::Autonomous => "autonomous",
            Mode::Joystick => "joystick",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StopLevel {
    None,
    Protective,
    Emergency,
}

impl StopLevel {
    pub fn as_str(self) -> &'static str {
        match self {
            StopLevel::None => "none",
            StopLevel::Protective => "protective",
            StopLevel::Emergency => "emergency",
        }
    }
}

/// Version check on connect.
#[derive(Clone, Copy, Debug)]
pub struct Hello {
    pub major: u16,
    #[allow(dead_code)]
    pub minor: u16,
}

pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

/// Joystick-format command from the gateway: continuous values + discrete request.
/// After `valid_for` seconds the continuous values become zero and the receiver switches to stand.
#[derive(Clone, Debug, PartialEq)]
pub struct JoyCommand {
    pub stamp: f64,
    pub walk: [f64; 3],  // vx, vy m/s, wz rad/s, robot frame
    pub stand: [f64; 4], // dz m, roll, pitch, yaw rad
    pub request: Option<PolicyRequest>,
    pub valid_for: f64, // s
}

impl JoyCommand {
    pub fn new(request: Option<PolicyRequest>, walk: [f64; 3], stand: [f64; 4], valid_for: f64) -> Result<Self, String> {
        if !(valid_for > 0.0) {
            return Err(format!("valid_for: must be > 0 (got {valid_for})"));
        }
        Ok(JoyCommand { stamp: now(), walk, stand, request, valid_for })
    }

    pub fn to_cdr(&self, seq: u32) -> Vec<u8> {
        let mut w = Writer::new();
        w.u16(MAJOR);
        w.u16(MINOR);
        w.f64(self.stamp);
        w.u32(seq);
        w.u8(SOURCE_GATEWAY);
        w.u8(self.request.map(PolicyRequest::code).unwrap_or(REQUEST_NONE));
        for v in self.walk.iter().chain(self.stand.iter()) {
            w.f64(*v);
        }
        w.f64(self.valid_for);
        w.buf
    }
}

pub fn heartbeat_cdr(component: &str, counter: u32, stamp: f64) -> Vec<u8> {
    let mut w = Writer::new();
    w.u16(MAJOR);
    w.u16(MINOR);
    w.f64(stamp);
    w.string(component);
    w.u32(counter);
    w.buf
}

pub fn speech_cdr(text: &str, seq: u32, stamp: f64) -> Vec<u8> {
    let mut w = Writer::new();
    w.u16(MAJOR);
    w.u16(MINOR);
    w.f64(stamp);
    w.u32(seq);
    w.u8(SOURCE_GATEWAY);
    w.string(text);
    w.buf
}

/// Controller (or simulated robot) status, RobotStatus.msg. Only the fields the gateway reads are kept.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct RobotStatusMsg {
    pub major: u16,
    pub minor: u16,
    pub mode: u8,
    pub policy: u8, // JoyCommand REQUEST_* value of the running policy
    pub stop_level: u8,
    pub switching: bool,
    pub fallen: bool,
    pub pose_settled: bool,
    pub watchdog_tripped: bool,
    pub last_command_seq: u32,
    pub battery_soc: f64, // 0..1, negative = unknown
}

impl RobotStatusMsg {
    pub fn from_cdr(data: &[u8]) -> Option<Self> {
        let mut r = Reader::new(data)?;
        let major = r.u16()?;
        let minor = r.u16()?;
        r.f64()?; // stamp
        r.u32()?; // seq
        let mode = r.u8()?;
        let policy = r.u8()?;
        let stop_level = r.u8()?;
        let switching = r.u8()? != 0;
        let fallen = r.u8()? != 0;
        let pose_settled = r.u8()? != 0;
        let watchdog_tripped = r.u8()? != 0;
        let last_command_seq = r.u32()?;
        for _ in 0..6 {
            r.f64()?; // cmd_vx, cmd_vy, cmd_wz, meas_vx, meas_vy, meas_wz
        }
        let battery_soc = r.f64()?;
        Some(RobotStatusMsg {
            major,
            minor,
            mode,
            policy,
            stop_level,
            switching,
            fallen,
            pose_settled,
            watchdog_tripped,
            last_command_seq,
            battery_soc,
        })
    }
}

/// True when the bytes are a complete PolicySwitched message.
pub fn policy_switched_ok(data: &[u8]) -> bool {
    fn read(data: &[u8]) -> Option<()> {
        let mut r = Reader::new(data)?;
        r.u16()?; // major
        r.u16()?; // minor
        r.f64()?; // stamp
        r.u8()?; // policy
        r.u32()?; // command_seq
        Some(())
    }
    read(data).is_some()
}

const HEADER: usize = 4;

struct Writer {
    buf: Vec<u8>,
}

impl Writer {
    fn new() -> Self {
        Writer { buf: vec![0x00, 0x01, 0x00, 0x00] } // plain CDR, little endian
    }

    fn align(&mut self, n: usize) {
        while (self.buf.len() - HEADER) % n != 0 {
            self.buf.push(0);
        }
    }

    fn u8(&mut self, v: u8) {
        self.buf.push(v);
    }

    fn u16(&mut self, v: u16) {
        self.align(2);
        self.buf.extend_from_slice(&v.to_le_bytes());
    }

    fn u32(&mut self, v: u32) {
        self.align(4);
        self.buf.extend_from_slice(&v.to_le_bytes());
    }

    fn f64(&mut self, v: f64) {
        self.align(8);
        self.buf.extend_from_slice(&v.to_le_bytes());
    }

    fn string(&mut self, s: &str) {
        self.u32(s.len() as u32 + 1); // length counts the closing NUL
        self.buf.extend_from_slice(s.as_bytes());
        self.buf.push(0);
    }
}

struct Reader<'a> {
    data: &'a [u8],
    pos: usize,
    le: bool,
}

impl<'a> Reader<'a> {
    fn new(data: &'a [u8]) -> Option<Self> {
        // Encapsulation header: 00 01 = plain CDR little endian, 00 00 = big endian.
        if data.len() < HEADER || data[0] != 0 || data[1] > 1 {
            return None;
        }
        Some(Reader { data, pos: HEADER, le: data[1] == 1 })
    }

    fn take<const N: usize>(&mut self, align: usize) -> Option<[u8; N]> {
        while (self.pos - HEADER) % align != 0 {
            self.pos += 1;
        }
        let bytes = self.data.get(self.pos..self.pos + N)?;
        self.pos += N;
        bytes.try_into().ok()
    }

    fn u8(&mut self) -> Option<u8> {
        self.take::<1>(1).map(|b| b[0])
    }

    fn u16(&mut self) -> Option<u16> {
        let b = self.take::<2>(2)?;
        Some(if self.le { u16::from_le_bytes(b) } else { u16::from_be_bytes(b) })
    }

    fn u32(&mut self) -> Option<u32> {
        let b = self.take::<4>(4)?;
        Some(if self.le { u32::from_le_bytes(b) } else { u32::from_be_bytes(b) })
    }

    fn f64(&mut self) -> Option<f64> {
        let b = self.take::<8>(8)?;
        Some(if self.le { f64::from_le_bytes(b) } else { f64::from_be_bytes(b) })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Reference bytes below were produced by the Python definitions (pycdr2 IdlStruct.serialize()).

    fn hex(bytes: &[u8]) -> String {
        bytes.iter().map(|b| format!("{b:02x}")).collect()
    }

    fn unhex(s: &str) -> Vec<u8> {
        (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect()
    }

    #[test]
    fn joy_command_bytes() {
        let cmd = JoyCommand {
            stamp: 1234.5,
            walk: [0.1, -0.05, 0.3],
            stand: [-0.01, 0.02, 0.03, 0.04],
            request: Some(PolicyRequest::Walk),
            valid_for: 2.5,
        };
        assert_eq!(
            hex(&cmd.to_cdr(7)),
            "00010000010001000000000000000000004a934007000000020100009a9999999999b93f9a9999999999a9bf\
             333333333333d33f7b14ae47e17a84bf7b14ae47e17a943fb81e85eb51b89e3f7b14ae47e17aa43f0000000000000440"
        );
    }

    #[test]
    fn joy_command_without_request() {
        let cmd = JoyCommand { stamp: 0.0, walk: [0.0; 3], stand: [0.0; 4], request: None, valid_for: 1.0 };
        let bytes = cmd.to_cdr(1);
        assert_eq!(bytes.len(), 92);
        assert_eq!((bytes[24], bytes[25]), (SOURCE_GATEWAY, REQUEST_NONE));
    }

    #[test]
    fn heartbeat_bytes() {
        assert_eq!(
            hex(&heartbeat_cdr(HEARTBEAT_COMPONENT, 9, 1234.5)),
            "00010000010001000000000000000000004a93401500000068756d616e6f69645f6c6c6d5f676174657761790000000009000000"
        );
    }

    #[test]
    fn speech_bytes() {
        assert_eq!(
            hex(&speech_cdr("hello", 3, 1234.5)),
            "00010000010001000000000000000000004a934003000000020000000600000068656c6c6f00"
        );
        // non-ASCII text is UTF-8, the length counts bytes
        assert_eq!(
            hex(&speech_cdr("h\u{e9}", 3, 1234.5)),
            "00010000010001000000000000000000004a934003000000020000000400000068c3a900"
        );
    }

    const STATUS: &str = "00010000010001000000000000000000004a93400b00000001020101000101002a0000009a9999999999b93f\
                          9a9999999999c93f333333333333d33f9a9999999999d93f000000000000e03f333333333333e33f000000000000e83f";

    #[test]
    fn robot_status_from_bytes() {
        let st = RobotStatusMsg::from_cdr(&unhex(STATUS)).unwrap();
        assert_eq!(
            st,
            RobotStatusMsg {
                major: 1,
                minor: 1,
                mode: 1,
                policy: 2,
                stop_level: 1,
                switching: true,
                fallen: false,
                pose_settled: true,
                watchdog_tripped: true,
                last_command_seq: 42,
                battery_soc: 0.75,
            }
        );
    }

    #[test]
    fn malformed_status_is_ignored() {
        let good = unhex(STATUS);
        assert!(RobotStatusMsg::from_cdr(&good[..good.len() - 1]).is_none());
        assert!(RobotStatusMsg::from_cdr(&[]).is_none());
        let mut other = good.clone();
        other[1] = 7; // not plain CDR
        assert!(RobotStatusMsg::from_cdr(&other).is_none());
    }

    #[test]
    fn policy_switched_bytes() {
        let good = unhex("00010000010001000000000000000000004a93400200000005000000");
        assert!(policy_switched_ok(&good));
        assert!(!policy_switched_ok(&good[..good.len() - 1]));
    }

    #[test]
    fn version_check() {
        assert!(is_compatible(MAJOR));
        assert!(!is_compatible(MAJOR + 1));
    }
}

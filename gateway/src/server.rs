//! MCP server (stdio) exposing the gateway tools.
//!
//! Run by an MCP client as a stdio MCP server. The MCP port is never opened on a network.

use std::collections::BTreeMap;
use std::sync::Arc;

use rmcp::model::{
    CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock, Implementation, JsonObject,
    ListToolsResult, PaginatedRequestParams, ServerCapabilities, ServerConfig, Tool,
};
use rmcp::service::RequestContext;
use rmcp::{ErrorData, RoleServer, ServerHandler};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

use crate::audit::dumps;
use crate::config::Settings;
use crate::gateway::Gateway;

const INSTRUCTIONS: &str = "Tools to command a biped humanoid robot. Moving tools return a task id at once; \
call wait_for_task(task_id) to get the end event. Values out of range are clipped and the \
clipped values are returned. The real joystick and the emergency stop always win over these tools.";

/// A number as C's "%g" prints it (6 significant digits, no trailing zeros).
pub fn fmt_g(x: f64) -> String {
    if x.is_nan() {
        return "nan".to_string();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf" } else { "-inf" }.to_string();
    }
    if x == 0.0 {
        return if x.is_sign_negative() { "-0" } else { "0" }.to_string();
    }
    fn strip(s: &str) -> &str {
        if s.contains('.') { s.trim_end_matches('0').trim_end_matches('.') } else { s }
    }
    let sci = format!("{:.5e}", x); // d.ddddde[-]x, rounded to 6 significant digits
    let (mantissa, exp) = sci.split_once('e').unwrap_or((sci.as_str(), "0"));
    let exp: i32 = exp.parse().unwrap_or(0);
    if !(-4..6).contains(&exp) {
        let sign = if exp < 0 { '-' } else { '+' };
        format!("{}e{sign}{:02}", strip(mantissa), exp.abs())
    } else {
        strip(&format!("{:.*}", (5 - exp) as usize, x)).to_string()
    }
}

fn range(r: (f64, f64)) -> String {
    format!("[{}, {}]", fmt_g(r.0), fmt_g(r.1))
}

/// Tool names and descriptions, in the order they are listed.
pub fn descriptions(s: &Settings) -> Vec<(&'static str, String)> {
    let (walk, stand) = (&s.limits.walk, &s.limits.stand);
    vec![
        (
            "walk",
            format!(
                "Walk with a velocity for a duration, then return to standing. Robot frame: vx forward m/s \
                 {}, vy left m/s {}, wz turn left rad/s {}, \
                 duration s (0, {}]. A velocity left out is 0; duration is required. Returns a task id.",
                range(walk[0]),
                range(walk[1]),
                range(walk[2]),
                fmt_g(s.max_motion_time)
            ),
        ),
        (
            "set_stand_pose",
            format!(
                "Hold a standing trunk pose. dz height m \
                 {}, roll rad {}, pitch rad (nose down +) {}, \
                 yaw rad {}. Switches to the stand policy first if needed. Returns a task id.",
                range(stand[0]),
                range(stand[1]),
                range(stand[2]),
                range(stand[3])
            ),
        ),
        ("switch_policy", "Switch the running policy: 'walk' or 'stand'. Returns a task id.".to_string()),
        (
            "stop",
            "Stop moving and stand still. Ends the running moving task as cancelled. Always accepted.".to_string(),
        ),
        (
            "say",
            format!("Speak a short sentence (max {} characters). Never state safety status.", s.say_max_length),
        ),
        (
            "wait_for_task",
            format!(
                "Wait until a task ends or the timeout passes (max {} s). Returns the end event, \
                 or status 'running' with the current sequence number.",
                fmt_g(s.max_wait)
            ),
        ),
        ("cancel", "Cancel a task. Returns accepted, already_terminal or unknown.".to_string()),
        ("get_status", "Robot mode, running policy, stop level, link, battery and active task.".to_string()),
    ]
}

/// Identifies the tool definitions in the audit log: SHA-256 over the descriptions as JSON with
/// sorted keys, first 16 hex digits. The descriptions are ASCII.
pub fn tooldefs_hash(descs: &[(&'static str, String)]) -> String {
    let sorted: BTreeMap<&str, &str> = descs.iter().map(|(name, d)| (*name, d.as_str())).collect();
    let digest = Sha256::digest(dumps(&sorted).as_bytes());
    digest.iter().take(8).map(|b| format!("{b:02x}")).collect()
}

fn title(name: &str) -> String {
    // "task_id" -> "Task Id"
    name.split('_')
        .map(|w| {
            let mut c = w.chars();
            c.next().map(|f| f.to_uppercase().chain(c).collect::<String>()).unwrap_or_default()
        })
        .collect::<Vec<_>>()
        .join(" ")
}

// Arguments are typed loosely so that malformed calls reach the gateway: there they are rejected
// with a task id and an audit entry instead of failing in the MCP layer.
fn schema(tool: &str) -> JsonObject {
    let optional = |names: &[&str], kind: &str, default: Value| -> Value {
        let mut props = JsonObject::new();
        for n in names {
            props.insert(n.to_string(), json!({"default": default, "title": title(n), "type": kind}));
        }
        Value::Object(props)
    };
    let task_id = json!({"title": "Task Id", "type": "string"});
    let (properties, required) = match tool {
        "walk" => {
            let mut props = optional(&["vx", "vy", "wz"], "number", json!(0.0));
            props["duration"] = json!({"default": null, "title": "Duration", "type": "number"});
            (props, None)
        }
        "set_stand_pose" => (optional(&["dz", "roll", "pitch", "yaw"], "number", json!(0.0)), None),
        "switch_policy" => (optional(&["policy"], "string", Value::Null), None),
        "say" => (optional(&["text"], "string", Value::Null), None),
        "wait_for_task" => (
            json!({
                "task_id": task_id,
                "timeout": {"anyOf": [{"type": "number"}, {"type": "null"}], "default": null, "title": "Timeout"},
            }),
            Some(json!(["task_id"])),
        ),
        "cancel" => (json!({"task_id": task_id}), Some(json!(["task_id"]))),
        _ => (json!({}), None),
    };
    let mut s = JsonObject::new();
    s.insert("properties".to_string(), properties);
    if let Some(required) = required {
        s.insert("required".to_string(), required);
    }
    s.insert("title".to_string(), json!(format!("{tool}Arguments")));
    s.insert("type".to_string(), json!("object"));
    s
}

/// A string holding JSON null, a list or an object is taken as that value, as MCP clients that
/// wrap arguments in strings expect. Strings holding a number, a string, true or false stay strings.
fn pre_parse(args: &mut JsonObject, fields: &[&str]) {
    for name in fields {
        if let Some(Value::String(s)) = args.get(*name) {
            if let Ok(parsed) = serde_json::from_str::<Value>(s) {
                if parsed.is_null() || parsed.is_array() || parsed.is_object() {
                    args.insert(name.to_string(), parsed);
                }
            }
        }
    }
}

fn task_id(args: &JsonObject) -> Result<&str, String> {
    match args.get("task_id") {
        Some(Value::String(s)) => Ok(s.as_str()),
        Some(_) => Err("task_id: Input should be a valid string".to_string()),
        None => Err("task_id: Field required".to_string()),
    }
}

fn timeout(args: &JsonObject) -> Result<Option<f64>, String> {
    let bad = || "timeout: Input should be a valid number".to_string();
    match args.get("timeout") {
        None | Some(Value::Null) => Ok(None),
        Some(Value::Number(n)) => n.as_f64().map(Some).ok_or_else(bad),
        Some(Value::Bool(b)) => Ok(Some(if *b { 1.0 } else { 0.0 })),
        Some(Value::String(s)) => s.trim().parse::<f64>().map(Some).map_err(|_| bad()),
        Some(_) => Err(bad()),
    }
}

pub struct Server {
    gateway: Arc<Gateway>,
    tools: Vec<Tool>,
}

impl Server {
    pub fn new(gateway: Arc<Gateway>) -> Self {
        let tools = descriptions(&gateway.s).into_iter().map(|(name, d)| Tool::new(name, d, schema(name))).collect();
        Server { gateway, tools }
    }

    #[cfg(test)]
    pub fn tools(&self) -> &[Tool] {
        &self.tools
    }

    /// Run one tool. Ok: the tool's result object. Err: the text of a failed call.
    pub async fn call(&self, name: &str, mut args: JsonObject) -> Result<Value, String> {
        let g = &self.gateway;
        // a number left out is 0; anything else left out is null and is rejected by the gateway
        let arg = |args: &JsonObject, key: &str, default: Value| args.get(key).cloned().unwrap_or(default);
        let num = |args: &JsonObject, key: &str| arg(args, key, json!(0.0));
        let result = match name {
            "walk" => {
                pre_parse(&mut args, &["vx", "vy", "wz", "duration"]);
                let duration = arg(&args, "duration", Value::Null);
                g.walk(&num(&args, "vx"), &num(&args, "vy"), &num(&args, "wz"), &duration, None)
            }
            "set_stand_pose" => {
                pre_parse(&mut args, &["dz", "roll", "pitch", "yaw"]);
                g.set_stand_pose(&num(&args, "dz"), &num(&args, "roll"), &num(&args, "pitch"), &num(&args, "yaw"), None)
            }
            "switch_policy" => {
                pre_parse(&mut args, &["policy"]);
                g.switch_policy(&arg(&args, "policy", Value::Null), None)
            }
            "stop" => g.stop(None),
            "say" => {
                pre_parse(&mut args, &["text"]);
                let text = arg(&args, "text", Value::Null);
                g.say(&text, None).await
            }
            "wait_for_task" => {
                pre_parse(&mut args, &["timeout"]);
                match (task_id(&args), timeout(&args)) {
                    (Ok(id), Ok(t)) => g.wait_for_task(id, t).await,
                    (Err(e), _) | (_, Err(e)) => Err(e),
                }
            }
            "cancel" => match task_id(&args) {
                Ok(id) => g.cancel(id),
                Err(e) => Err(e),
            },
            "get_status" => g.get_status(),
            _ => return Err(format!("Unknown tool: {name}")),
        };
        result.map_err(|e| format!("Error executing tool {name}: {e}"))
    }
}

impl ServerHandler for Server {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build())
            .with_server_info(Implementation::new("gateway", env!("CARGO_PKG_VERSION")))
            .with_instructions(INSTRUCTIONS)
    }

    async fn list_tools(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        Ok(ListToolsResult::with_all_items(self.tools.clone()))
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        _context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let args = request.arguments.unwrap_or_default();
        let result = match self.call(&request.name, args).await {
            // the result object as indented JSON text
            Ok(value) => {
                CallToolResult::success(vec![ContentBlock::text(serde_json::to_string_pretty(&value).unwrap_or_default())])
            }
            Err(text) => CallToolResult::error(vec![ContentBlock::text(text)]),
        };
        Ok(result.into())
    }
}

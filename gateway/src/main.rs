//! gateway: the gate between an LLM and the robot. An MCP server over stdio.

mod audit;
mod checks;
mod config;
mod gateway;
mod robot;
mod robot_zenoh;
mod server;
mod wire;

#[cfg(test)]
mod tests;

use std::path::{Path, PathBuf};
use std::sync::Arc;

use rmcp::transport::stdio;
use rmcp::ServiceExt;

const USAGE: &str = "usage: gateway [-h] [--config CONFIG]\n\ngateway MCP server (stdio)";

/// The config path from the command line: `--config <path>` or `--config=<path>`.
fn parse_args() -> Result<PathBuf, String> {
    let mut config = PathBuf::from(config::DEFAULT_CONFIG);
    let mut args = std::env::args().skip(1);
    while let Some(a) = args.next() {
        if a == "-h" || a == "--help" {
            println!("{USAGE}");
            std::process::exit(0);
        } else if a == "--config" {
            config = PathBuf::from(args.next().ok_or("argument --config: expected one argument")?);
        } else if let Some(v) = a.strip_prefix("--config=") {
            config = PathBuf::from(v);
        } else {
            return Err(format!("unrecognized arguments: {a}"));
        }
    }
    Ok(config)
}

fn run(config: &Path) -> Result<(), String> {
    let settings = config::load_settings(config)?;
    if settings.robot_kind != "zenoh" {
        return Err(format!("unknown robot kind '{}'", settings.robot_kind));
    }
    // The link opens and the robot's version is checked before the tools are offered.
    let robot = Arc::new(robot_zenoh::ZenohRobot::open(settings.robot_link.clone())?);
    let hash = server::tooldefs_hash(&server::descriptions(&settings));
    let audit = audit::AuditLog::new(&settings.audit_dir, &settings.model_id, &hash)?;
    let gateway = Arc::new(gateway::Gateway::new(settings, robot, audit)?);
    gateway.connect().map_err(|e| e.to_string())?;

    // One worker thread runs every task: a hung gateway stops its heartbeat (robot watchdog).
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(1)
        .enable_all()
        .build()
        .map_err(|e| format!("runtime: {e}"))?;
    runtime.block_on(async {
        let service = server::Server::new(gateway).serve(stdio()).await.map_err(|e| format!("mcp: {e}"))?;
        service.waiting().await.map_err(|e| format!("mcp: {e}"))?;
        Ok(())
    })
}

fn main() {
    let config = match parse_args() {
        Ok(c) => c,
        Err(e) => {
            eprintln!("{USAGE}\ngateway: error: {e}");
            std::process::exit(2);
        }
    };
    // Leave at once when the client closes stdin or on an error: nothing is kept waiting.
    match run(&config) {
        Ok(()) => std::process::exit(0),
        Err(e) => {
            eprintln!("gateway: {e}");
            std::process::exit(1);
        }
    }
}

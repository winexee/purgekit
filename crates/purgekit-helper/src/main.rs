//! PurgeKit Privileged Helper (`purgekit-helper`)
//!
//! Security model (fail-closed):
//! - Invoked ONLY via `pkexec` when the user explicitly selects system-level items.
//! - NEVER accepts file paths from the caller; only fixed, allowlisted admin item IDs.
//! - Strictly rejects any user-level item ID, unknown ID, malformed ID, or extra argument.
//! - Verifies effective UID == 0 via `/proc/self/status` (zero `unsafe` code); fails closed
//!   if not running as root or if UID cannot be verified.
//! - Outputs structured JSON to stdout.

use std::env;
use std::fs;
use std::process::ExitCode;

use purgekit_core::catalog::find_item;
use purgekit_core::json_codec::escape_json;
use purgekit_core::{clean_admin_items, clean_results_to_json, is_valid_item_id};

#[derive(Debug, PartialEq, Eq)]
enum HelperCommand {
    Version,
    CleanAdmin(Vec<String>),
}

fn parse_and_validate_args(args: &[String]) -> Result<HelperCommand, String> {
    if args.is_empty() {
        return Err("Missing command. Expected: clean --ids <id1,id2>".to_string());
    }

    match args[0].as_str() {
        "version" if args.len() == 1 => Ok(HelperCommand::Version),
        "clean" => {
            if args.len() != 3 || args[1] != "--ids" {
                return Err("Invalid arguments. Expected: clean --ids <id1,id2>".to_string());
            }
            let mut validated = Vec::new();
            for raw in args[2].split(',') {
                let id = raw.trim();
                if id.is_empty() {
                    continue;
                }
                if !is_valid_item_id(id) {
                    return Err(format!("Rejected malformed item id: {id}"));
                }
                let Some(item) = find_item(id) else {
                    return Err(format!("Rejected unknown item id: {id}"));
                };
                if !item.requires_admin {
                    return Err(format!(
                        "Fail-closed: refusing to process non-admin item '{id}' as root"
                    ));
                }
                if !validated.iter().any(|existing| existing == id) {
                    validated.push(id.to_string());
                }
            }
            if validated.is_empty() {
                return Err("No valid admin item IDs provided".to_string());
            }
            Ok(HelperCommand::CleanAdmin(validated))
        }
        other => Err(format!("Rejected unsupported command: {other}")),
    }
}

/// Parses Linux `/proc/self/status` `Uid:` line (`real effective saved fs`).
/// Fails closed (returns `false`) on any missing/malformed data.
fn is_effective_root_from_status(status_text: &str) -> bool {
    for line in status_text.lines() {
        if let Some(rest) = line.strip_prefix("Uid:") {
            let mut fields = rest.split_whitespace();
            let _real = fields.next();
            let Some(effective) = fields.next() else {
                return false;
            };
            return effective == "0";
        }
    }
    false
}

fn is_effective_root() -> bool {
    match fs::read_to_string("/proc/self/status") {
        Ok(content) => is_effective_root_from_status(&content),
        Err(_) => false,
    }
}

fn print_error_json(msg: &str) {
    println!(
        "{{\"ok\":false,\"error\":{},\"freed_bytes\":0,\"deleted_files\":0,\"items\":[]}}",
        escape_json(msg)
    );
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();

    let cmd = match parse_and_validate_args(&args) {
        Ok(c) => c,
        Err(e) => {
            print_error_json(&e);
            return ExitCode::from(2);
        }
    };

    match cmd {
        HelperCommand::Version => {
            println!("{{\"ok\":true,\"version\":\"{}\"}}", env!("CARGO_PKG_VERSION"));
            ExitCode::SUCCESS
        }
        HelperCommand::CleanAdmin(ids) => {
            if !is_effective_root() {
                print_error_json(
                    "Fail-closed: purgekit-helper must be executed with root privileges via pkexec",
                );
                return ExitCode::from(1);
            }

            let results = clean_admin_items(&ids);
            println!("{}", clean_results_to_json(&results));
            ExitCode::SUCCESS
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_allowlisted_admin_ids() {
        let args = vec![
            "clean".to_string(),
            "--ids".to_string(),
            "apt_cache,journald_logs,flatpak_unused,snap_disabled_revisions,pacman_cache"
                .to_string(),
        ];
        assert_eq!(
            parse_and_validate_args(&args).unwrap(),
            HelperCommand::CleanAdmin(vec![
                "apt_cache".to_string(),
                "journald_logs".to_string(),
                "flatpak_unused".to_string(),
                "snap_disabled_revisions".to_string(),
                "pacman_cache".to_string(),
            ])
        );
    }

    #[test]
    fn rejects_user_items_fail_closed() {
        let args = vec![
            "clean".to_string(),
            "--ids".to_string(),
            "thumbnails".to_string(),
        ];
        let err = parse_and_validate_args(&args).unwrap_err();
        assert!(err.contains("non-admin"));
    }

    #[test]
    fn rejects_path_injection_and_unknown_args() {
        let bad1 = vec![
            "clean".to_string(),
            "--ids".to_string(),
            "/etc/passwd".to_string(),
        ];
        assert!(parse_and_validate_args(&bad1).is_err());

        let bad2 = vec![
            "clean".to_string(),
            "--ids".to_string(),
            "apt_cache".to_string(),
            "--extra".to_string(),
        ];
        assert!(parse_and_validate_args(&bad2).is_err());
    }

    #[test]
    fn parses_proc_self_status_euid() {
        assert!(is_effective_root_from_status("Name:\tpurgekit\nUid:\t1000\t0\t0\t0\n"));
        assert!(!is_effective_root_from_status("Name:\tpurgekit\nUid:\t1000\t1000\t1000\t1000\n"));
        assert!(!is_effective_root_from_status("corrupted"));
    }
}

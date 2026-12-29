//! User-space CLI frontend to `clearbox-core` used by the GTK 4 GUI.
//!
//! Commands:
//!   clearbox-cli list
//!   clearbox-cli scan [--ids id1,id2]
//!   clearbox-cli clean --ids id1,id2

use std::env;
use std::path::PathBuf;
use std::process::ExitCode;

use clearbox_core::{
    catalog_to_json, clean_results_to_json, clean_user_items, is_valid_item_id, scan_catalog,
    scan_results_to_json,
};

fn resolve_home_dir() -> Result<PathBuf, String> {
    env::var_os("HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .ok_or_else(|| "HOME environment variable is not set or not absolute".to_string())
}

fn parse_ids_arg(raw: &str) -> Result<Vec<String>, String> {
    let mut ids = Vec::new();
    for part in raw.split(',') {
        let trimmed = part.trim();
        if trimmed.is_empty() {
            continue;
        }
        if !is_valid_item_id(trimmed) {
            return Err(format!("Invalid item id: {trimmed}"));
        }
        if !ids.iter().any(|existing| existing == trimmed) {
            ids.push(trimmed.to_string());
        }
    }
    if ids.is_empty() {
        return Err("No item IDs provided".to_string());
    }
    Ok(ids)
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.is_empty() {
        eprintln!("Usage: clearbox-cli <list|scan|clean> [--ids id1,id2]");
        return ExitCode::from(2);
    }

    match args[0].as_str() {
        "list" => {
            println!("{}", catalog_to_json());
            ExitCode::SUCCESS
        }
        "scan" => {
            let home = match resolve_home_dir() {
                Ok(h) => h,
                Err(e) => {
                    eprintln!("{e}");
                    return ExitCode::FAILURE;
                }
            };
            let ids = if args.len() == 1 {
                None
            } else if args.len() == 3 && args[1] == "--ids" {
                match parse_ids_arg(&args[2]) {
                    Ok(v) => Some(v),
                    Err(e) => {
                        eprintln!("{e}");
                        return ExitCode::from(2);
                    }
                }
            } else {
                eprintln!("Invalid arguments for scan");
                return ExitCode::from(2);
            };

            let results = scan_catalog(&home, ids.as_deref());
            println!("{}", scan_results_to_json(&results));
            ExitCode::SUCCESS
        }
        "clean" => {
            if args.len() != 3 || args[1] != "--ids" {
                eprintln!("Usage: clearbox-cli clean --ids id1,id2");
                return ExitCode::from(2);
            }
            let home = match resolve_home_dir() {
                Ok(h) => h,
                Err(e) => {
                    eprintln!("{e}");
                    return ExitCode::FAILURE;
                }
            };
            let ids = match parse_ids_arg(&args[2]) {
                Ok(v) => v,
                Err(e) => {
                    eprintln!("{e}");
                    return ExitCode::from(2);
                }
            };
            let results = clean_user_items(&home, &ids);
            println!("{}", clean_results_to_json(&results));
            ExitCode::SUCCESS
        }
        _ => {
            eprintln!("Unknown command: {}", args[0]);
            ExitCode::from(2)
        }
    }
}

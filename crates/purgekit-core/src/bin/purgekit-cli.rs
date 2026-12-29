//! User-space CLI frontend to `purgekit-core` used by the GTK 4 GUI.
//!
//! Commands:
//!   purgekit-cli list
//!   purgekit-cli scan [--ids id1,id2]
//!   purgekit-cli clean --ids id1,id2 [--mode trash|permanent]
//!   purgekit-cli large-files [--min-mb 100]
//!   purgekit-cli trash-file --path /home/user/Downloads/big.iso

use std::env;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use purgekit_core::disk_health::list_physical_disks_json;
use purgekit_core::fs_guard::{move_file_to_trash, DeleteMode};
use purgekit_core::json_codec::escape_json;
use purgekit_core::large_files::{
    analyze_large_files_with_progress, large_files_report_to_json,
};
use purgekit_core::trash_manager::{
    delete_trash_items_permanently, empty_trash, list_trash_items, restore_trash_items,
    trash_list_to_json, trash_op_to_json,
};
use purgekit_core::{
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
        eprintln!(
            "Usage: purgekit-cli <list|scan|clean|large-files|trash-file> [options]"
        );
        return ExitCode::from(2);
    }

    match args[0].as_str() {
        "list" => {
            println!("{}", catalog_to_json());
            ExitCode::SUCCESS
        }
        "list-disks" => {
            println!("{}", list_physical_disks_json());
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
            let mut ids_raw: Option<&str> = None;
            let mut mode = DeleteMode::Trash;

            let mut i = 1;
            while i < args.len() {
                match args[i].as_str() {
                    "--ids" if i + 1 < args.len() => {
                        ids_raw = Some(&args[i + 1]);
                        i += 2;
                    }
                    "--mode" if i + 1 < args.len() => {
                        match args[i + 1].as_str() {
                            "trash" => mode = DeleteMode::Trash,
                            "permanent" => mode = DeleteMode::Permanent,
                            other => {
                                eprintln!("Unsupported delete mode: {other}");
                                return ExitCode::from(2);
                            }
                        }
                        i += 2;
                    }
                    other => {
                        eprintln!("Unknown argument for clean: {other}");
                        return ExitCode::from(2);
                    }
                }
            }

            let Some(ids_raw) = ids_raw else {
                eprintln!("Usage: purgekit-cli clean --ids id1,id2 [--mode trash|permanent]");
                return ExitCode::from(2);
            };
            let home = match resolve_home_dir() {
                Ok(h) => h,
                Err(e) => {
                    eprintln!("{e}");
                    return ExitCode::FAILURE;
                }
            };
            let ids = match parse_ids_arg(ids_raw) {
                Ok(v) => v,
                Err(e) => {
                    eprintln!("{e}");
                    return ExitCode::from(2);
                }
            };
            let results = clean_user_items(&home, &ids, mode);
            println!("{}", clean_results_to_json(&results));
            ExitCode::SUCCESS
        }
        "large-files" => {
            let mut min_mb: u64 = 100;
            let mut emit_progress = false;
            let mut i = 1;
            while i < args.len() {
                match args[i].as_str() {
                    "--min-mb" if i + 1 < args.len() => {
                        match args[i + 1].parse::<u64>() {
                            Ok(v) if v >= 1 => min_mb = v,
                            _ => {
                                eprintln!("Invalid --min-mb value");
                                return ExitCode::from(2);
                            }
                        }
                        i += 2;
                    }
                    "--progress" => {
                        emit_progress = true;
                        i += 1;
                    }
                    other => {
                        eprintln!("Unknown argument for large-files: {other}");
                        return ExitCode::from(2);
                    }
                }
            }
            let home = match resolve_home_dir() {
                Ok(h) => h,
                Err(e) => {
                    eprintln!("{e}");
                    return ExitCode::FAILURE;
                }
            };
            let report = analyze_large_files_with_progress(
                &home,
                min_mb * 1024 * 1024,
                200,
                15,
                emit_progress,
            );
            println!("{}", large_files_report_to_json(&report));
            ExitCode::SUCCESS
        }
        "trash-list" => {
            let home = match resolve_home_dir() {
                Ok(h) => h,
                Err(e) => {
                    eprintln!("{e}");
                    return ExitCode::FAILURE;
                }
            };
            println!("{}", trash_list_to_json(&list_trash_items(&home)));
            ExitCode::SUCCESS
        }
        "trash-restore" => {
            if args.len() < 3 || args[1] != "--names" {
                eprintln!("Usage: purgekit-cli trash-restore --names <n1> [n2...]");
                return ExitCode::from(2);
            }
            let home = match resolve_home_dir() {
                Ok(h) => h,
                Err(e) => {
                    eprintln!("{e}");
                    return ExitCode::FAILURE;
                }
            };
            let names: Vec<String> = args[2..].to_vec();
            println!("{}", trash_op_to_json(&restore_trash_items(&home, &names)));
            ExitCode::SUCCESS
        }
        "trash-delete" => {
            if args.len() < 3 || args[1] != "--names" {
                eprintln!("Usage: purgekit-cli trash-delete --names <n1> [n2...]");
                return ExitCode::from(2);
            }
            let home = match resolve_home_dir() {
                Ok(h) => h,
                Err(e) => {
                    eprintln!("{e}");
                    return ExitCode::FAILURE;
                }
            };
            let names: Vec<String> = args[2..].to_vec();
            println!(
                "{}",
                trash_op_to_json(&delete_trash_items_permanently(&home, &names))
            );
            ExitCode::SUCCESS
        }
        "trash-empty" => {
            let home = match resolve_home_dir() {
                Ok(h) => h,
                Err(e) => {
                    eprintln!("{e}");
                    return ExitCode::FAILURE;
                }
            };
            println!("{}", trash_op_to_json(&empty_trash(&home)));
            ExitCode::SUCCESS
        }
        "trash-file" => {
            if args.len() != 3 || args[1] != "--path" {
                eprintln!("Usage: purgekit-cli trash-file --path <abs_path>");
                return ExitCode::from(2);
            }
            let home = match resolve_home_dir() {
                Ok(h) => h,
                Err(e) => {
                    eprintln!("{e}");
                    return ExitCode::FAILURE;
                }
            };
            let target = Path::new(&args[2]);
            match move_file_to_trash(target, &home) {
                Ok(bytes) => {
                    println!("{{\"ok\":true,\"freed_bytes\":{bytes}}}");
                    ExitCode::SUCCESS
                }
                Err(e) => {
                    println!("{{\"ok\":false,\"error\":{}}}", escape_json(&e.to_string()));
                    ExitCode::FAILURE
                }
            }
        }
        _ => {
            eprintln!("Unknown command: {}", args[0]);
            ExitCode::from(2)
        }
    }
}

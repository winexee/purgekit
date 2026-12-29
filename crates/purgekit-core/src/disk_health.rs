//! Physical disk discovery (`lsblk`) and fail-closed S.M.A.R.T. health inspection (`smartctl`).
//!
//! Security model:
//! - Listing disks runs as normal user via `lsblk -J -d -o NAME,MODEL,SIZE,ROTA,TRAN,TYPE`.
//! - Reading S.M.A.R.T. data runs ONLY via `purgekit-helper disk-health <device>` and strictly
//!   enforces `^/dev/(sd[a-z]+|nvme[0-9]+n[0-9]+)$` + `S_IFBLK` block device check.

use std::fs;
use std::os::unix::fs::FileTypeExt;
use std::path::Path;
use std::process::Command;

use crate::json_codec::escape_json;

const SAFE_PATH_ENV: &str = "/usr/sbin:/usr/bin:/sbin:/bin";

/// Strictly validates that `device` matches `^/dev/(sd[a-z]+|nvme[0-9]+n[0-9]+)$`.
/// Rejects partitions (`sda1`, `nvme0n1p1`), traversal, symlinks, and arbitrary paths.
pub fn validate_block_device_path(device: &str) -> Result<(), String> {
    let Some(name) = device.strip_prefix("/dev/") else {
        return Err(format!("Rejected device path (must start with /dev/): {device}"));
    };
    if name.is_empty() || name.contains('/') || name.contains("..") {
        return Err(format!("Rejected malformed device path: {device}"));
    }

    // Case 1: sd[a-z]+
    if let Some(rest) = name.strip_prefix("sd") {
        if !rest.is_empty() && rest.bytes().all(|b| b.is_ascii_lowercase()) {
            return Ok(());
        }
        return Err(format!("Rejected SATA/SCSI device path: {device}"));
    }

    // Case 2: nvme[0-9]+n[0-9]+
    if let Some(rest) = name.strip_prefix("nvme") {
        if let Some((ctrl, ns)) = rest.split_once('n') {
            let valid_ctrl = !ctrl.is_empty() && ctrl.bytes().all(|b| b.is_ascii_digit());
            let valid_ns = !ns.is_empty() && ns.bytes().all(|b| b.is_ascii_digit());
            if valid_ctrl && valid_ns {
                return Ok(());
            }
        }
        return Err(format!("Rejected NVMe device path: {device}"));
    }

    Err(format!(
        "Rejected unsupported device path (expected /dev/sdX or /dev/nvmeXnY): {device}"
    ))
}

/// Checks if `smartctl` is available in standard system paths.
pub fn find_smartctl_binary() -> Option<&'static str> {
    ["/usr/sbin/smartctl", "/usr/bin/smartctl", "/sbin/smartctl"]
        .into_iter()
        .find(|&candidate| Path::new(candidate).is_file())
}

/// Lists physical block devices as normal user using `lsblk -J -d -o NAME,MODEL,SIZE,ROTA,TRAN,TYPE`.
pub fn list_physical_disks_json() -> String {
    let smartctl_installed = find_smartctl_binary().is_some();
    let lsblk_res = Command::new("lsblk")
        .env_clear()
        .env("PATH", SAFE_PATH_ENV)
        .args(["-J", "-d", "-b", "-o", "NAME,MODEL,SIZE,ROTA,TRAN,TYPE"])
        .output();

    match lsblk_res {
        Ok(out) if out.status.success() => {
            let raw = String::from_utf8_lossy(&out.stdout).trim().to_string();
            if raw.starts_with('{') && raw.ends_with('}') {
                format!(
                    "{{\"ok\":true,\"smartctl_installed\":{smartctl_installed},\"lsblk\":{raw}}}"
                )
            } else {
                format!(
                    "{{\"ok\":false,\"smartctl_installed\":{smartctl_installed},\"error\":\"Unexpected lsblk output\",\"lsblk\":{{\"blockdevices\":[]}}}}"
                )
            }
        }
        Ok(out) => {
            let err = String::from_utf8_lossy(&out.stderr);
            format!(
                "{{\"ok\":false,\"smartctl_installed\":{smartctl_installed},\"error\":{},\"lsblk\":{{\"blockdevices\":[]}}}}",
                escape_json(err.trim())
            )
        }
        Err(e) => {
            format!(
                "{{\"ok\":false,\"smartctl_installed\":{smartctl_installed},\"error\":{},\"lsblk\":{{\"blockdevices\":[]}}}}",
                escape_json(&format!("Failed to execute lsblk: {e}"))
            )
        }
    }
}

/// Runs read-only `smartctl -j -i -H -A <device>` for a validated real block device.
/// Called exclusively by `purgekit-helper` under root privileges.
pub fn read_smart_health_json(device: &str) -> Result<String, String> {
    validate_block_device_path(device)?;

    let path = Path::new(device);
    let meta = fs::symlink_metadata(path)
        .map_err(|e| format!("Cannot inspect device '{device}': {e}"))?;
    if meta.file_type().is_symlink() {
        return Err(format!("Refusing symlink device path: {device}"));
    }
    if !meta.file_type().is_block_device() {
        return Err(format!("Path is not a real block device: {device}"));
    }

    let Some(smartctl) = find_smartctl_binary() else {
        return Ok(format!(
            "{{\"ok\":false,\"smartctl_missing\":true,\"device\":{},\"error\":\"smartctl is not installed (sudo apt install smartmontools)\"}}",
            escape_json(device)
        ));
    };

    let output = Command::new(smartctl)
        .env_clear()
        .env("PATH", SAFE_PATH_ENV)
        .args(["-j", "-i", "-H", "-A", device])
        .output()
        .map_err(|e| format!("Failed to execute smartctl: {e}"))?;

    let exit_code = output.status.code().unwrap_or(-1);
    let raw = String::from_utf8_lossy(&output.stdout).trim().to_string();

    if raw.starts_with('{') && raw.ends_with('}') {
        Ok(format!(
            "{{\"ok\":true,\"smartctl_missing\":false,\"device\":{},\"exit_code\":{exit_code},\"smartctl\":{raw}}}",
            escape_json(device)
        ))
    } else {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let msg = if !stderr.trim().is_empty() {
            stderr.trim().to_string()
        } else {
            format!("smartctl returned non-JSON output (exit {exit_code})")
        };
        Ok(format!(
            "{{\"ok\":false,\"smartctl_missing\":false,\"device\":{},\"exit_code\":{exit_code},\"error\":{}}}",
            escape_json(device),
            escape_json(&msg)
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_valid_block_device_names() {
        assert!(validate_block_device_path("/dev/sda").is_ok());
        assert!(validate_block_device_path("/dev/sdb").is_ok());
        assert!(validate_block_device_path("/dev/sdaa").is_ok());
        assert!(validate_block_device_path("/dev/nvme0n1").is_ok());
        assert!(validate_block_device_path("/dev/nvme12n3").is_ok());
    }

    #[test]
    fn rejects_invalid_or_partition_device_paths() {
        for bad in [
            "",
            "/etc/passwd",
            "/dev/sda1",
            "/dev/nvme0n1p1",
            "/dev/loop0",
            "/dev/vda",
            "/dev/sdA",
            "/dev/sda;id",
            "/dev/../etc/shadow",
            "/dev/nvme0n",
            "/dev/nvmen1",
        ] {
            assert!(
                validate_block_device_path(bad).is_err(),
                "Expected rejection for '{bad}'"
            );
        }
    }
}

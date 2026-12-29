"""Unit tests for PurgeKit Python updater, distro matching, SHA-256, and SMART parser."""

import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

# Allow running via `python3 -m unittest discover -s tests`
REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "gui"))

from purgekit_app.backend import parse_smartctl_json  # noqa: E402
from purgekit_app.updater import (  # noqa: E402
    ReleaseAsset,
    UpdateCheckResult,
    _stream_to_file_limited,
    detect_distro_tag,
    is_trusted_download_url,
    parse_semver,
    record_update_history,
    select_distro_asset,
    verify_detached_signature,
    verify_sha256,
)


class TestUpdaterSecurity(unittest.TestCase):
    def test_distro_detection_supported_and_unsupported(self) -> None:
        self.assertEqual(detect_distro_tag('ID=pardus\nVERSION_ID="23"\n'), "pardus")
        self.assertEqual(detect_distro_tag('ID=ubuntu\nVERSION_ID="24.04"\n'), "ubuntu")
        self.assertEqual(detect_distro_tag('ID=debian\nVERSION_ID="12"\n'), "debian12")
        self.assertEqual(
            detect_distro_tag('ID=debian\nVERSION_ID="13"\nVERSION_CODENAME=trixie\n'),
            "debian13",
        )
        # Unsupported distros must return None (fail-closed, no fallback)
        self.assertIsNone(detect_distro_tag('ID=fedora\nVERSION_ID="41"\n'))
        self.assertIsNone(detect_distro_tag('ID=arch\n'))
        self.assertIsNone(detect_distro_tag('ID=debian\nVERSION_ID="11"\n'))

    def test_strict_distro_asset_selection_no_generic_fallback(self) -> None:
        rel = UpdateCheckResult(
            current_version="1.0.2",
            latest_version="1.0.3",
            update_available=True,
            assets={
                "purgekit_1.0.3-ubuntu_amd64.deb": ReleaseAsset(
                    "purgekit_1.0.3-ubuntu_amd64.deb",
                    "https://github.com/winexee/purgekit/releases/download/v1.0.3/purgekit_1.0.3-ubuntu_amd64.deb",
                ),
                "purgekit_1.0.3_amd64.deb": ReleaseAsset(
                    "purgekit_1.0.3_amd64.deb",
                    "https://github.com/winexee/purgekit/releases/download/v1.0.3/purgekit_1.0.3_amd64.deb",
                ),
            },
        )
        # Exact match succeeds
        asset = select_distro_asset(rel, "ubuntu")
        self.assertEqual(asset.name, "purgekit_1.0.3-ubuntu_amd64.deb")

        # Missing exact distro MUST fail closed even though generic _amd64.deb exists
        with self.assertRaises(RuntimeError):
            select_distro_asset(rel, "pardus")

        # Unsupported distro (None) MUST fail closed
        with self.assertRaises(RuntimeError):
            select_distro_asset(rel, None)

    def test_trusted_url_and_redirect_validation(self) -> None:
        self.assertTrue(
            is_trusted_download_url(
                "https://github.com/winexee/purgekit/releases/download/v1.0.2/SHA256SUMS.txt"
            )
        )
        self.assertTrue(
            is_trusted_download_url(
                "https://objects.githubusercontent.com/github-production-release-asset/123"
            )
        )
        self.assertFalse(
            is_trusted_download_url("http://github.com/winexee/purgekit/releases/download/v1/a.deb")
        )
        self.assertFalse(is_trusted_download_url("https://evil.example.com/purgekit.deb"))

    def test_sha256_verification_pass_and_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            deb = Path(td) / "purgekit_1.0.3-debian12_amd64.deb"
            deb.write_bytes(b"verified-deb-payload")
            good_hash = hashlib.sha256(b"verified-deb-payload").hexdigest()

            self.assertTrue(verify_sha256(deb, f"{good_hash}  {deb.name}\n"))
            self.assertFalse(verify_sha256(deb, f"{'0' * 64}  {deb.name}\n"))
            self.assertFalse(verify_sha256(deb, f"{good_hash}  other_file.deb\n"))
            self.assertFalse(verify_sha256(deb, ""))
            self.assertFalse(verify_sha256(deb, f"not-a-hex-hash  {deb.name}\n"))

    def test_download_size_limit_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "limited.bin"
            # Within limit succeeds
            n = _stream_to_file_limited(io.BytesIO(b"a" * 100), out, max_bytes=128)
            self.assertEqual(n, 100)

            # Exceeding limit raises ValueError
            with self.assertRaises(ValueError):
                _stream_to_file_limited(io.BytesIO(b"b" * 200), out, max_bytes=128)

    def test_semver_and_signature_hook_and_history(self) -> None:
        self.assertTrue(parse_semver("v1.0.3") > parse_semver("1.0.2"))
        self.assertFalse(parse_semver("v1.0.2") > parse_semver("1.0.2"))

        ok, msg = verify_detached_signature(Path("/tmp/fake.deb"), None)
        self.assertTrue(ok)
        self.assertEqual(msg, "not_configured")

        with tempfile.TemporaryDirectory() as td:
            hist = Path(td) / "update_history.json"
            record_update_history("1.0.3", "ubuntu", "a" * 64, "installed", history_file=hist)
            entries = json.loads(hist.read_text(encoding="utf-8"))
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["version"], "1.0.3")
            self.assertEqual(entries[0]["distro"], "ubuntu")
            self.assertEqual(entries[0]["status"], "installed")


class TestSmartParser(unittest.TestCase):
    def test_nvme_healthy(self) -> None:
        res = parse_smartctl_json(
            "/dev/nvme0n1",
            {
                "model_name": "Samsung SSD 980 PRO",
                "smart_status": {"passed": True},
                "nvme_smart_health_information_log": {
                    "percentage_used": 5,
                    "available_spare": 100,
                    "temperature": 37,
                    "power_on_hours": 1500,
                },
            },
        )
        self.assertEqual(res.status, "healthy")
        self.assertEqual(res.nvme_remaining_life_pct, 95)
        self.assertEqual(res.nvme_available_spare_pct, 100)
        self.assertEqual(res.temperature_c, 37)
        self.assertEqual(res.power_on_hours, 1500)

    def test_sata_caution_and_critical_and_vm_unsupported(self) -> None:
        caution = parse_smartctl_json(
            "/dev/sda",
            {
                "smart_status": {"passed": True},
                "temperature": {"current": 42},
                "ata_smart_attributes": {"table": [{"id": 5, "raw": {"value": 2}}]},
            },
        )
        self.assertEqual(caution.status, "caution")
        self.assertEqual(caution.sata_reallocated_sectors, 2)

        critical = parse_smartctl_json("/dev/sda", {"smart_status": {"passed": False}})
        self.assertEqual(critical.status, "critical")

        vm = parse_smartctl_json("/dev/sda", {"smart_support": {"available": False}})
        self.assertTrue(vm.smart_unsupported)
        self.assertEqual(vm.status, "unsupported")


class TestLocalStateStore(unittest.TestCase):
    def test_smart_and_maintenance_history_and_export(self) -> None:
        from purgekit_app.models import DiskHealthResult
        from purgekit_app.state_store import LocalStateStore

        with tempfile.TemporaryDirectory() as td:
            store = LocalStateStore(state_dir=Path(td))
            first = DiskHealthResult(
                device="/dev/nvme0n1",
                ok=True,
                status="healthy",
                temperature_c=36,
                nvme_remaining_life_pct=98,
            )
            prev1 = store.record_smart_snapshot(first)
            self.assertIsNone(prev1)

            second = DiskHealthResult(
                device="/dev/nvme0n1",
                ok=True,
                status="healthy",
                temperature_c=39,
                nvme_remaining_life_pct=97,
            )
            prev2 = store.record_smart_snapshot(second)
            self.assertIsNotNone(prev2)
            assert prev2 is not None
            self.assertEqual(prev2["temperature_c"], 36)
            self.assertEqual(len(store.get_smart_history("/dev/nvme0n1")), 2)

            store.record_scan_event(1024 * 1024, 15)
            st = store.record_clean_event(512 * 1024, 10, 1, "trash")
            self.assertEqual(st["total_cleaned_files"], 10)
            self.assertEqual(st["total_failed_ops"], 1)

            export_file = Path(td) / "export.json"
            store.export_all_history(export_file)
            exported = json.loads(export_file.read_text(encoding="utf-8"))
            self.assertEqual(exported["telemetry"], "none")
            self.assertIn("/dev/nvme0n1", exported["smart_history"])
            self.assertEqual(exported["maintenance"]["total_cleaned_files"], 10)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent


class TestInstallers(unittest.TestCase):
    def test_shell_scripts_pass_bash_syntax_check(self) -> None:
        for name in ("install.sh", "uninstall.sh"):
            script = PLUGIN_ROOT / name
            self.assertTrue(script.is_file(), f"Missing {name}")
            res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"Syntax error in {name}: {res.stderr}")

    def test_install_sh_dry_run_and_sandboxed_install_uninstall_roundtrip(self) -> None:
        install_sh = PLUGIN_ROOT / "install.sh"
        uninstall_sh = PLUGIN_ROOT / "uninstall.sh"

        # 1. Dry-run check
        dry = subprocess.run(
            ["bash", str(install_sh), "--dry-run", "--with-title"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("[dry-run] No files were modified.", dry.stdout)

        # 2. Full sandboxed install & uninstall inside an isolated temporary HOME
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            agy_dir = fake_home / ".gemini" / "antigravity-cli"
            agy_dir.mkdir(parents=True)
            settings = agy_dir / "settings.json"
            settings.write_text(json.dumps({"model": "Gemini 4 Neon", "notifications": True}) + "\n", encoding="utf-8")

            res = subprocess.run(
                [
                    "bash",
                    str(install_sh),
                    "--home",
                    str(fake_home),
                    "--source",
                    str(PLUGIN_ROOT),
                    "--with-title",
                    "--no-prewarm",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            installed_plugin = fake_home / ".gemini" / "config" / "plugins" / "tokscale-budget"
            self.assertTrue((installed_plugin / "plugin.json").is_file())
            self.assertTrue((installed_plugin / "skills" / "usage-pro" / "SKILL.md").is_file())
            self.assertTrue((fake_home / ".local" / "bin" / "agy-usage").is_file())
            merged = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(merged["model"], "Gemini 4 Neon")
            self.assertTrue(merged["notifications"])
            self.assertIn("tokscale-budget", merged["statusLine"]["command"])
            self.assertTrue(merged["statusLine"]["stack_with_default"])
            self.assertIn("tokscale-budget", merged["title"]["command"])
            mode = stat.S_IMODE(settings.stat().st_mode)
            self.assertEqual(mode, 0o600)
            # Backup file should have been created
            backups = list(agy_dir.glob("settings.json.bak.*"))
            self.assertEqual(len(backups), 1)

            un = subprocess.run(
                ["bash", str(uninstall_sh), "--home", str(fake_home), "--purge-data"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(un.returncode, 0, un.stderr + un.stdout)
            self.assertFalse(installed_plugin.exists())
            self.assertFalse((fake_home / ".local" / "bin" / "agy-usage").exists())
            self.assertFalse((agy_dir / "tokscale-budget").exists())
            cleaned = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(cleaned["model"], "Gemini 4 Neon")
            self.assertNotIn("statusLine", cleaned)
            self.assertNotIn("title", cleaned)

    def test_windows_powershell_installers_include_admin_and_stub_safeguards(self) -> None:
        install_ps1 = (PLUGIN_ROOT / "install.ps1").read_text(encoding="utf-8")
        uninstall_ps1 = (PLUGIN_ROOT / "uninstall.ps1").read_text(encoding="utf-8")

        # Verify critical Windows safeguards are present
        self.assertIn("WindowsBuiltInRole]::Administrator", install_ps1)
        self.assertIn("Microsoft\\WindowsApps", install_ps1)
        self.assertIn("UTF8Encoding($false)", install_ps1)
        self.assertIn("icacls", install_ps1)
        self.assertIn("statusline.cmd", install_ps1)
        self.assertIn("title.cmd", install_ps1)
        self.assertIn("agy-usage.cmd", install_ps1)

        self.assertIn("WindowsBuiltInRole]::Administrator", uninstall_ps1)
        self.assertIn("UTF8Encoding($false)", uninstall_ps1)
        self.assertIn("Managed by tokscale-budget", uninstall_ps1)

        # Verify balanced curly braces in both PowerShell scripts
        for name, content in (("install.ps1", install_ps1), ("uninstall.ps1", uninstall_ps1)):
            self.assertEqual(content.count("{"), content.count("}"), f"Unbalanced braces in {name}")


if __name__ == "__main__":
    unittest.main()

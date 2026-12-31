"""Tests for Android SDLC Plugin Contract (`stack-plugin.json`), Plugin Guards, `--stealth` Workdir, and Installer Coexistence."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
RUNNER_SCRIPTS = REPO_ROOT / "skills" / "test-runner" / "scripts"

for p in (SCRIPTS_DIR, RUNNER_SCRIPTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import android_plugin_guards
import workdir


class TestAndroidPluginAndStealthInstall(unittest.TestCase):
    def test_stack_plugin_manifest_is_valid_api_v1(self) -> None:
        manifest = json.loads((REPO_ROOT / "stack-plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["plugin_api_version"], 1)
        self.assertEqual(manifest["stack_id"], "android")
        self.assertIn("stealth_workdir", manifest["capabilities"])
        self.assertTrue((REPO_ROOT / manifest["guard_module"]).is_file())

    def test_plugin_guard_blocks_pm_clear_unauthorized_avd_and_domain_imports(self) -> None:
        # 1. Always blocks adb shell pm clear
        dec1, r1 = android_plugin_guards.evaluate(
            "run_command",
            {"CommandLine": "adb -s emulator-5554 shell pm clear com.example.app"},
        )
        self.assertEqual(dec1, "deny")
        self.assertIn("[device-data-preservation-guard]", r1)

        # 2. Blocks unauthorized AVD when ANDROID_SDLC_ALLOWED_AVDS is configured
        prev = os.environ.get("ANDROID_SDLC_ALLOWED_AVDS")
        os.environ["ANDROID_SDLC_ALLOWED_AVDS"] = "Figma_Size"
        try:
            dec2, r2 = android_plugin_guards.evaluate(
                "Bash",
                {"command": "emulator -avd Pixel_8_API_35 -no-snapshot"},
            )
            self.assertEqual(dec2, "deny")
            self.assertIn("[allowed-avd-guard]", r2)

            dec3, _ = android_plugin_guards.evaluate(
                "Bash",
                {"command": "emulator -avd Figma_Size"},
            )
            self.assertEqual(dec3, "allow")
        finally:
            if prev is None:
                os.environ.pop("ANDROID_SDLC_ALLOWED_AVDS", None)
            else:
                os.environ["ANDROID_SDLC_ALLOWED_AVDS"] = prev

        # 3. Delegates Clean Architecture domain purity check in-process
        dec4, r4 = android_plugin_guards.evaluate(
            "write_file",
            {
                "Path": "app/src/main/java/com/app/domain/OrderUseCase.kt",
                "Content": "import android.os.Bundle\nclass OrderUseCase",
            },
        )
        self.assertEqual(dec4, "deny")
        self.assertIn("[domain-purity-guard]", r4)

    def test_installer_stealth_plugins_d_and_clean_uninstall_preserve_sibling_plugins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            app_dir = base / "sample-android-app"
            app_dir.mkdir()
            (app_dir / "settings.gradle.kts").write_text('rootProject.name = "sample"\n', encoding="utf-8")
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=app_dir, check=True)

            # Pre-seed a sibling plugin in plugins.d/ios.json to prove Android install/uninstall NEVER deletes iOS
            ios_pd = app_dir / ".agents" / "hooks" / "plugins.d"
            ios_pd.mkdir(parents=True)
            (ios_pd / "ios.json").write_text(json.dumps({"kit_id": "ios", "plugin_api_version": 1}), encoding="utf-8")

            env = os.environ.copy()
            env["HOME"] = str(fake_home)
            env["GIT_CONFIG_GLOBAL"] = str(fake_home / ".gitconfig")

            try:
                res_in = subprocess.run(
                    [str(REPO_ROOT / "install.sh"), "--project", str(app_dir), "--stealth"],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertIn("Stealth work folder configured", res_in.stdout)
                self.assertTrue((app_dir / ".agents" / "hooks" / "plugins.d" / "android.json").is_file())
                self.assertTrue((app_dir / ".agents" / "hooks" / "plugins.d" / "ios.json").is_file())
                self.assertFalse((app_dir / ".agents" / "hooks.json").is_symlink())
                self.assertTrue((app_dir / ".agents" / "scripts" / "android" / "init_worktree.py").exists())
                self.assertTrue((app_dir / ".agents" / "rules" / "android-sdlc-workdir.md").is_symlink())

                # Verify workdir.py resolves the external stealth directory
                prev_cwd = Path.cwd()
                try:
                    os.chdir(app_dir)
                    resolved_work = workdir.work_dir()
                    self.assertEqual(resolved_work.name, "sample-android-app")
                    self.assertTrue((resolved_work / "plans").is_dir())
                finally:
                    os.chdir(prev_cwd)

                # Uninstall Android: android.json removed, but ios.json and physical hooks.json remain intact!
                subprocess.run(
                    [str(REPO_ROOT / "install.sh"), "--project", str(app_dir), "--stealth", "--uninstall"],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertFalse((app_dir / ".agents" / "hooks" / "plugins.d" / "android.json").exists())
                self.assertTrue((app_dir / ".agents" / "hooks" / "plugins.d" / "ios.json").is_file())
                self.assertTrue((app_dir / ".agents" / "hooks.json").is_file())
            finally:
                import shutil
                shutil.rmtree(REPO_ROOT / "work" / "sample-android-app", ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

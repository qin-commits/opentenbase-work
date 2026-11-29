"""Exercise installation and read-only verification using disposable destinations."""
import sys
from pathlib import Path
from unittest import mock
import subprocess
from concurrent.futures import ThreadPoolExecutor
import unittest

from harness import ROOT, Sandbox


class Installer(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)
        self.env = dict(self.box.env, OTB_SKILLS_DIR="skills lab", OTB_BIN_DIR="local bin")
        self.skill = self.box.path / "skills lab/opentenbase-ops"
        self.link = self.box.path / "local bin/otbctl"

    def install(self, *args):
        return subprocess.run([str(ROOT/"install.sh"), *args], env=self.env, cwd=self.box.path,
                              capture_output=True, text=True)

    def test_help_invalid_options_and_missing_install_do_not_create_directories(self):
        for args, expected in [(("--help",), 0), (("-h",), 0), (("--other",), 2),
                               (("--check","extra"), 2), (("--check",), 1)]:
            self.assertEqual(self.install(*args).returncode, expected)
            self.assertFalse(self.link.parent.exists())
            self.assertFalse(self.skill.parent.exists())

    def test_check_finds_changed_missing_and_misdirected_files_without_repair(self):
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.install("--check").returncode, 0)
        module = self.skill/"scripts/plugins/table_info.py"
        missing = self.skill/"scripts/maintenance_check.py"
        module.write_text("# field edit")
        missing.unlink()
        self.link.unlink()
        self.link.symlink_to(ROOT/"skills/opentenbase-ops/scripts/otbctl")
        check = self.install("--check")
        self.assertEqual(check.returncode, 1)
        for name in (module.name, missing.name, "otbctl"):
            self.assertIn(name, check.stderr)
        self.assertEqual(module.read_text(), "# field edit")
        self.assertFalse(missing.exists())
        self.assertTrue(self.link.samefile(ROOT/"skills/opentenbase-ops/scripts/otbctl"))

    def test_link_publication_failure_rolls_back_and_retry_succeeds(self):
        skill = ROOT / "skills/opentenbase-ops"
        sys.path.insert(0, str(skill/"scripts"))
        from skill_install import install, skill_files
        with mock.patch.object(Path, "symlink_to", side_effect=OSError("publication failed")):
            with self.assertRaises(OSError):
                install(skill, self.skill, self.link, skill_files(skill))
        self.assertFalse(self.skill.exists())
        self.assertFalse(self.link.is_symlink())
        self.assertEqual(list(self.skill.parent.iterdir()), [])
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.install("--check").returncode, 0)
        self.assertEqual(self.install().returncode, 1)

    def test_competing_installs_share_only_the_successful_command(self):
        envs = [dict(self.env, OTB_SKILLS_DIR="skills-" + str(i)) for i in range(4)]
        def run(env):
            return subprocess.run([str(ROOT/"install.sh")], cwd=self.box.path, env=env,
                                  capture_output=True).returncode
        with ThreadPoolExecutor(max_workers=4) as pool:
            codes = list(pool.map(run, envs))
        self.assertEqual(sorted(codes), [0, 1, 1, 1])
        for env, code in zip(envs, codes):
            target = self.box.path / env["OTB_SKILLS_DIR"] / "opentenbase-ops"
            self.assertEqual(target.exists(), code == 0)
            if code == 0:
                self.assertTrue(self.link.samefile(target/"scripts/otbctl"))

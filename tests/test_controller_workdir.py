import json
import subprocess
import sys
import unittest

from harness import CLI, Sandbox


class ControllerDirectory(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)
        self.base = self.box.path
        self.command = self.base / "relative-ctl"
        self.command.write_text("#!" + sys.executable + "\nfrom pathlib import Path\n"
                                + f"Path({str(self.base / 'observed')!r}).write_text(str(Path.cwd()))\n"
                                + "print('[Result] Total: 1, Running: 1, Stopped: 0, Unknown: 0')\n")
        self.command.chmod(0o755)
        self.env = dict(self.box.env, OTB_CTL="./relative-ctl", XDG_STATE_HOME=str(self.base / "state"))

    def status(self):
        p = subprocess.run([sys.executable, str(CLI), "status"], cwd=self.base, env=self.env,
                           capture_output=True, text=True, timeout=3)
        return p.returncode, json.loads(p.stdout)

    def test_fallback_when_native_logs_cannot_be_a_directory(self):
        del self.env["OTB_CTL_WORKDIR"]
        (self.base / "logs").write_text("preserve")
        self.assertEqual(self.status()[0], 0)
        work = self.base / "state/opentenbase-ops"
        self.assertEqual((self.base / "observed").read_text(), str(work))
        self.assertTrue((work / "logs").is_dir())
        self.assertEqual((self.base / "logs").read_text(), "preserve")

    def test_normal_directory_and_explicit_override(self):
        del self.env["OTB_CTL_WORKDIR"]
        self.assertEqual(self.status()[0], 0)
        self.assertEqual((self.base / "observed").read_text(), str(self.base))
        dest = self.base / "operator"
        self.env["OTB_CTL_WORKDIR"] = str(dest)
        self.assertEqual(self.status()[0], 0)
        self.assertEqual((self.base / "observed").read_text(), str(dest))

    def test_invalid_explicit_directory_returns_config(self):
        self.env["OTB_CTL_WORKDIR"] = str(self.command)
        code, reply = self.status()
        self.assertEqual((code, reply["error"]["code"]), (3, "config"))
        self.assertFalse((self.base / "observed").exists())

import json
import os
import subprocess
import sys
import unittest

from harness import ROOT


class PracticeSession(unittest.TestCase):
    def practice(self, commands):
        return subprocess.run([sys.executable, str(ROOT / "demo/practice.py")],
                              input="\n".join(commands), text=True, capture_output=True,
                              env=dict(os.environ, OTB_CTL="/unused/controller", PGHOST="unused.invalid"),
                              check=False, timeout=20)

    def test_cli_and_json_share_state_until_the_session_ends(self):
        commands = ["otbctl stop --node dn01", "stop --node dn01 --apply",
                    '{"operation":"inspect","arguments":{}}', "start --node dn01 --apply", "exit"]
        proc = self.practice(commands)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        preview, stopped, observed, started = [json.loads(line)["result"] for line in proc.stdout.splitlines()]
        self.assertEqual(preview["mode"], "preview")
        self.assertEqual(stopped["native"]["total"], 1)
        self.assertEqual(observed["sources"]["control"]["state"], "degraded")
        self.assertEqual(started["status"]["state"], "running")
        again = self.practice(["stop --node cn01 --apply"])
        self.assertEqual(json.loads(again.stdout)["result"]["status"]["running"], 2)

    def test_scripted_input_reports_an_error_and_allows_the_next_command(self):
        proc = self.practice(["stop --node unknown --apply", "status"])
        self.assertEqual(proc.returncode, 2)
        error, status = map(json.loads, proc.stdout.splitlines())
        self.assertEqual(error["error"]["code"], "input")
        self.assertEqual(status["result"]["running"], 3)

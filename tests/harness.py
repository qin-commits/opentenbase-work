import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "skills/opentenbase-ops/scripts/otbctl"


class Sandbox:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name).resolve()
        for tool in ("psql", "opentenbase_ctl"):
            (self.path / tool).symlink_to(ROOT / "tests/native_fixture.py")
        (self.path / "cluster.ini").write_text("[instance]\nname=course_fixture\n")
        (self.path / "node.log").write_text("INFO ready\nWARNING slow query\nINFO checkpoint\n")
        (self.path / "state.json").write_text(json.dumps({
            "online": True, "databases": {"postgres": []}, "roles": [], "acl": [],
        }))
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.path), PYTHONDONTWRITEBYTECODE="1",
                        PGHOST="cn.fixture.invalid", PGPORT="11000", PGUSER="course",
                        OTB_FIXTURE_DIR=str(self.path), OTB_CTL_WORKDIR=str(self.path), OTB_CTL_CONFIG=str(self.path / "cluster.ini"),
                        OTB_CTL=str(self.path / "opentenbase_ctl"), OTB_PSQL=str(self.path / "psql"),
                        OTB_LOG_FILE=str(self.path / "node.log"))

    def run(self, *args, request=None, raw=None):
        if request is not None:
            raw = json.dumps(request)
        proc = subprocess.run([sys.executable, str(CLI), *args], env=self.env, input=raw,
                              capture_output=True, text=True, check=False, timeout=8)
        return proc.returncode, json.loads(proc.stdout)

    def call(self, operation, **arguments):
        return self.run("invoke", request={"operation": operation, "arguments": arguments})

    def calls(self):
        path = self.path / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

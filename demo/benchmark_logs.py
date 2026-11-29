"""Measure bytes returned by Python file reads during identical snapshot and cursor polling workloads."""
import builtins
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]/"skills/opentenbase-ops/scripts"
sys.path.insert(0, str(SCRIPTS))
import ops


class ReadMeter:
    def __init__(self):
        self.count = 0
        self.native_pread = os.pread

    def pread(self, fd, length, offset):
        data = self.native_pread(fd, length, offset)
        self.count += len(data)
        return data

    def open(self, *args, **kwargs):
        meter = self
        stream = builtins.open(*args, **kwargs)
        class Metered:
            seek, fileno = stream.seek, stream.fileno
            def __enter__(self):
                return self
            def __exit__(self, *_):
                stream.close()
            def read(self, size):
                data = stream.read(size)
                meter.count += len(data)
                return data
            def readline(self, size):
                data = stream.readline(size)
                meter.count += len(data)
                return data
        return Metered()


def benchmark():
    polls = 24
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)/"node.log"
        path.write_bytes((b"INFO " + b"x"*122 + b"\n") * 65536)
        seed_bytes = path.stat().st_size
        args = {"contains":"BENCH_WARNING", "lines":20}
        meter = ReadMeter()
        variants = {op:{"read_bytes":0,"returned_lines":0} for op in ("logs","log-follow")}
        idle = {}
        with patch.dict(os.environ, OTB_LOG_FILE=str(path)), patch.object(ops, "open", meter.open, create=True), \
                patch.object(os, "pread", meter.pread):
            baseline = ops.execute("log-follow", dict(args,cursor="end"))
            cursor = baseline["next_cursor"]
            setup_bytes = meter.count
            for step in range(polls):
                if step >= polls // 2:
                    with path.open("ab") as writer:
                        writer.write(f"INFO poll {step}\n".encode())
                        if step in (12, 17, 22):
                            writer.write(f"BENCH_WARNING {step}\n".encode())
                for operation, totals in variants.items():
                    start = meter.count
                    if operation == "logs":
                        result = ops.execute(operation,args)
                        rows = result["lines"]
                    else:
                        result = ops.execute(operation,dict(args,cursor=cursor))
                        if result["status"] != "ok":
                            raise RuntimeError(result)
                        rows = result["records"]
                        cursor = result["next_cursor"]
                    totals["read_bytes"] += meter.count - start
                    totals["returned_lines"] += len(rows)
                    if step == polls // 2 - 1:
                        idle[operation] = dict(totals)
        return {"seed_bytes":seed_bytes,"idle_polls":polls//2,"total_polls":polls,
                "appended_bytes":path.stat().st_size-seed_bytes,"injected_warnings":3,
                "cursor_setup_read_bytes":setup_bytes,"idle":idle,"all_polls":variants}


if __name__ == "__main__":
    print(json.dumps(benchmark(),ensure_ascii=False,indent=2))

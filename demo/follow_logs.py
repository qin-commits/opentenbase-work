"""Consume bounded log-follow pages and save progress after writing each JSONL page."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

CLI = Path(__file__).resolve().parents[1] / "skills/opentenbase-ops/scripts/otbctl"


def resume(path, initial):
    try:
        with path.open("rb") as source:
            raw = source.read(2049)
    except FileNotFoundError:
        return initial
    if len(raw) > 2048:
        raise ValueError("检查点超过文件大小上限")
    state = json.loads(raw)
    if (not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("cursor"), str)
            or not state["cursor"].startswith("v1.") or len(state["cursor"]) > 160):
        raise ValueError("检查点格式无效")
    return state["cursor"]


def save(path, cursor):
    temp = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".otb-cursor-", delete=False)
    try:
        with temp:
            json.dump({"version":1, "cursor":cursor}, temp)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def emit(event, **fields):
    print(json.dumps({"event":event, **fields}, ensure_ascii=False), flush=True)


def run(args):
    path = args.checkpoint
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("另一个本地消费者正在使用这个检查点")
        cursor = resume(path, args.initial)
        entry = os.environ.get("OTB_LIVE_CLI", str(CLI))
        pages = 0
        while pages < args.max_pages:
            request = {"operation":"log-follow", "arguments":{"cursor":cursor, "lines":args.lines, "contains":args.contains}}
            proc = subprocess.run([sys.executable, entry, "invoke"], input=json.dumps(request), capture_output=True,
                                  text=True, encoding="utf-8", timeout=30)
            reply = json.loads(proc.stdout)
            if not reply["ok"]:
                emit("error", error=reply["error"])
                return proc.returncode or 4
            result = reply["result"]
            if result["status"] == "reset_required":
                emit("reset_required", reason=result["reason"], source_id=result["source_id"])
                if args.on_reset == "stop" or cursor in ("begin", "end"):
                    return 4
                cursor = args.on_reset
                continue
            # A downstream consumer may see a replay if this process exits between flush and replace.
            emit("page", result=result)
            save(path, result["next_cursor"])
            pages += 1
            cursor = result["next_cursor"]
            if not result["has_more"]:
                return 0
    return 0


def main():
    parser = argparse.ArgumentParser(description="分批输出日志，成功输出一页后原子保存游标")
    parser.add_argument("--checkpoint", type=Path, required=True, help="本地检查点文件")
    parser.add_argument("--initial", choices=("begin", "end"), default="begin", help="首次运行的起点")
    parser.add_argument("--on-reset", choices=("stop", "begin", "end"), default="stop", help="检测到文件变化后的起点")
    parser.add_argument("--contains", default="")
    parser.add_argument("--lines", type=int, default=20, help="每页最多匹配行数，1–200")
    parser.add_argument("--max-pages", type=int, default=8, help="本次最多读取页数")
    args = parser.parse_args()
    if args.max_pages < 1:
        parser.error("--max-pages 必须为正数")
    try:
        return run(args)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())

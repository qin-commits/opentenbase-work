#!/usr/bin/env python3
"""Run a private, stateful CLI practice session with temporary native test doubles."""
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from harness import Sandbox


def session(box):
    env = dict(box.env, OTB_BIN_DIR=str(box.path / "bin"), OTB_SKILLS_DIR=str(box.path / "skills"))
    subprocess.run([str(ROOT / "install.sh")], env=env, stdout=subprocess.DEVNULL, check=True)
    cli = str(box.path / "bin" / "otbctl")
    print("临时练习实例（原生工具替身）已就绪。输入 otbctl 子命令或一行 JSON。"
          "输入 help 查看用法，exit 结束并清理。", file=sys.stderr)
    interactive = sys.stdin.isatty()
    failure = 0
    while True:
        if interactive:
            print("练习 otbctl> ", end="", file=sys.stderr, flush=True)
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        if line == "exit":
            break
        data = ""
        if line.startswith("{"):
            args, data = ["invoke"], line
        else:
            try:
                args = shlex.split(line)
            except ValueError as exc:
                print(f"练习输入有误：{exc}", file=sys.stderr)
                failure = 2
                continue
            if args[:1] == ["otbctl"]:
                args.pop(0)
            if args == ["help"] or not args:
                args = ["--help"]
        # The installed entry, including native command execution, is the same as in a live session.
        completed = subprocess.run([cli, *args], env=env, input=data, text=True)
        if completed.returncode:
            failure = completed.returncode
    return 0 if interactive else failure


def main():
    box = Sandbox()
    try:
        return session(box)
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130
    finally:
        box.tmp.cleanup()


if __name__ == "__main__":
    sys.exit(main())

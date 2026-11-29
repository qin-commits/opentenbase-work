"""Build the course submission ZIP with stable names, permissions and timestamps."""
import argparse
import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/opentenbase-ops/scripts"))
from skill_install import skill_files

PREFIX = "opentenbase-agent-ops"
SKILL = "skills/opentenbase-ops"
EXECUTABLES = {"install.sh", f"{SKILL}/scripts/otbctl", "tests/native_fixture.py",
               "demo/agent.py", "demo/lab/bootstrap-ubuntu.sh"}
PATTERNS = (
    "README.md", "install.sh",
    "tests/*.py", "demo/*.py", "demo/*.md", "demo/*.html", "demo/运维演示.srt", "demo/lab/*.sh",
    "demo/templates/*.html", "demo/records/*.log", "demo/records/*.json", "demo/records/*.jsonl",
)


def package(root, output):
    files = {Path(SKILL) / relative for relative in skill_files(root / SKILL)}
    for pattern in PATTERNS:
        matched = list(root.glob(pattern))
        if not matched:
            raise ValueError(f"提交材料缺失: {pattern}")
        for path in matched:
            relative = path.relative_to(root)
            if any(part.startswith(".") for part in relative.parts):
                continue
            if path.resolve() != root.resolve() / relative or not path.is_file():
                raise ValueError(f"需要项目内的普通文件: {relative}")
            files.add(relative)
    if output.suffix.lower() != ".zip":
        raise ValueError("输出文件需要 .zip 后缀")
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as tmp:
        pending = Path(tmp.name)
    try:
        with ZipFile(pending, "w") as archive:
            for relative in sorted(files, key=lambda path: path.as_posix()):
                data = (root / relative).read_bytes()
                entry = ZipInfo(f"{PREFIX}/{relative.as_posix()}", date_time=(1980, 1, 1, 0, 0, 0))
                # Recover executable entry points even after extraction by a reader that drops POSIX mode bits.
                mode = 0o755 if relative.as_posix() in EXECUTABLES else 0o644
                entry.create_system = 3
                entry.external_attr = (stat.S_IFREG | mode) << 16
                archive.writestr(entry, data)
        with ZipFile(pending) as archive:
            bad = archive.testzip()
            if bad is not None:
                raise ValueError(f"归档校验失败: {bad}")
        digest = hashlib.sha256(pending.read_bytes()).hexdigest()
        os.replace(pending, output)
    finally:
        pending.unlink(missing_ok=True)
    return len(files), digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="输出 ZIP 文件路径")
    args = parser.parse_args()
    try:
        count, sha = package(ROOT, args.output)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"{count} files · SHA-256 {sha} · {args.output}")

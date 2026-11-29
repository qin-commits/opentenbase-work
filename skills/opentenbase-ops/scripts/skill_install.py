"""Install and verify the skill using the same resource inventory as the homework packager."""
import argparse
import filecmp
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile


def skill_files(skill):
    for filename in ("SKILL.md", "scripts/otbctl", "scripts/ops.py"):
        if not (skill / filename).is_file():
            raise ValueError(f"技能包缺少 {filename}")
    files = []

    def collect(path):
        if path.is_symlink():
            raise ValueError(f"技能资源应使用普通文件或目录: {path.relative_to(skill)}")
        if path.is_file():
            files.append(path.relative_to(skill))
        elif path.is_dir():
            for child in path.iterdir():
                if not (child.name.startswith(".") or child.name == "__pycache__" or child.suffix in (".pyc", ".pyo")):
                    collect(child)
        else:
            raise ValueError(f"无法读取技能资源: {path.relative_to(skill)}")

    collect(skill / "SKILL.md")
    for name in ("scripts", "agents", "references", "assets"):
        path = skill / name
        if os.path.lexists(path):
            collect(path)
    return sorted(files)


def verify(skill, target, link, files):
    errors = []
    for relative in files:
        installed = target / relative
        if (not installed.is_file() or installed.is_symlink()
                or not filecmp.cmp(skill / relative, installed, shallow=False)):
            errors.append(f"安装文件缺失或与当前技能包不一致: {relative}")
    entry = target / "scripts/otbctl"
    if not (link.is_symlink() and entry.is_file() and os.access(link, os.X_OK) and link.samefile(entry)):
        errors.append(f"命令链接失效或未指向本次技能安装: {link}")
    return errors


def install(skill, target, link, files):
    if os.path.lexists(target) or os.path.lexists(link):
        raise ValueError("安装位置已有同名技能或命令。可用 OTB_SKILLS_DIR 和 OTB_BIN_DIR 选择新位置。")
    target.parent.mkdir(parents=True, exist_ok=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".otb-install-") as staging:
        stage = Path(staging)
        for relative in files:
            dest = stage / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(skill / relative, dest)
        entry = stage / "scripts/otbctl"
        entry.chmod(entry.stat().st_mode | 0o111)
        # Claim the name exclusively. Publish the discovery file after all runtime resources.
        children = sorted(stage.iterdir(), key=lambda path: path.name == "SKILL.md")
        target.mkdir()
        try:
            for child in children:
                child.rename(target / child.name)
            link.symlink_to(target / "scripts/otbctl")
        except BaseException:
            # A signal after symlink creation leaves a complete installation in place.
            if not (link.is_symlink() and link.readlink() == target / "scripts/otbctl"):
                for child in children:
                    if not child.exists():
                        (target / child.name).rename(child)
                target.rmdir()
            raise


def main():
    parser = argparse.ArgumentParser(prog="install.sh", description="安装 OpenTenBase CLI 与技能包", allow_abbrev=False)
    parser.add_argument("--check", action="store_true", help="只读核对已安装的技能文件和命令链接")
    args = parser.parse_args()
    skill = Path(__file__).resolve().parents[1]
    skills = Path(os.environ.get("OTB_SKILLS_DIR") or Path.home() / ".agents/skills").resolve()
    target = skills / "opentenbase-ops"
    link = Path(os.environ.get("OTB_BIN_DIR") or Path.home() / ".local/bin") / "otbctl"
    try:
        files = skill_files(skill)
        if args.check:
            errors = verify(skill, target, link, files)
            if errors:
                print("\n".join(errors), file=sys.stderr)
                return 1
            print(f"安装校验通过: {link}")
        else:
            install(skill, target, link, files)
            print(f"Skill: {target}\nCLI:   {link}")
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, signal.default_int_handler)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)

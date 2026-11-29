"""A student can register an extra catalog plugin without editing the CLI or MCP."""
import json
import shutil
import subprocess
import unittest

from harness import ROOT, Sandbox


class ExtensionTest(unittest.TestCase):
    def test_extra_catalog_plugin_installs_and_dispatches(self):
        box = Sandbox()
        self.addCleanup(box.tmp.cleanup)
        dest = box.path / "exercise"
        source = ROOT / "skills/opentenbase-ops"
        shutil.copytree(source, dest / "skills/opentenbase-ops", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(ROOT / "install.sh", dest / "install.sh")
        skill = dest / "skills/opentenbase-ops"
        reference = skill / "references/目录查询/自定义查询.md"
        reference.parent.mkdir(parents=True)
        reference.write_text("查询目标数据库的名称。")
        assets = skill / "assets"
        assets.mkdir()
        (assets / "template.json").write_text("{}")
        plugins = skill / "scripts/plugins"
        (plugins / "database_name.py").write_text(
            'DESCRIPTION = "读取当前数据库名"\nARGUMENTS = ("database",)\n'
            'def statement(args):\n    return "SELECT current_database()"\n'
            'def result(args, output):\n    return {"name": output}\n')
        with (plugins / "__init__.py").open("a") as manifest:
            manifest.write('\nfrom . import database_name\nCATALOG_PLUGINS["database-name"] = database_name\n')
        psql = box.path / "pg-client"
        psql.write_text('#!/bin/sh\ncase "$PGOPTIONS" in *default_transaction_read_only=on) ;; *) exit 9 ;; esac\n'
                        'for arg do last=$arg; done\n[ "$last" = "SELECT current_database()" ] || exit 8\necho postgres\n')
        psql.chmod(0o755)
        env = dict(box.env, OTB_SKILLS_DIR=str(box.path/"installed"), OTB_BIN_DIR=str(box.path/"bin"),
                   OTB_PSQL=str(psql))
        subprocess.run([str(dest/"install.sh")], env=env, capture_output=True, check=True)
        installed = box.path/"installed/opentenbase-ops"
        self.assertEqual((installed/reference.relative_to(skill)).read_bytes(), reference.read_bytes())
        self.assertEqual((installed/"assets/template.json").read_text(), "{}")
        subprocess.run([str(dest/"install.sh"),"--check"], env=env, capture_output=True, check=True)
        entry = str(box.path/"bin/otbctl")
        definition = json.loads(subprocess.check_output([entry,"schema","database-name"], env=env))
        self.assertEqual(definition["required"], ["database"])
        result = json.loads(subprocess.check_output([entry,"database-name","--database","postgres"], env=env))
        self.assertEqual(result, {"ok":True,"operation":"database-name","result":{"name":"postgres"}})

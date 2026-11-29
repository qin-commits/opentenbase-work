import os
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile

from harness import ROOT

sys.path.insert(0, str(ROOT / "demo"))
from package_submission import PREFIX, package


class SubmissionArchive(unittest.TestCase):
    def test_rebuild_from_extracted_contents_is_identical(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            first, second = work/"first.zip", work/"second.zip"
            result = package(ROOT, first)
            with ZipFile(first) as archive:
                archive.extractall(work)
                for path in ("install.sh", "skills/opentenbase-ops/scripts/otbctl", "tests/native_fixture.py"):
                    self.assertEqual(archive.getinfo(f"{PREFIX}/{path}").external_attr >> 16, 0o100755)
            copied = work/PREFIX
            (copied/"before.json").write_text("{}")
            (copied/"demo/records/.scratch.log").write_text("temporary")
            os.utime(copied/"README.md", (1000000,1000000))
            self.assertEqual(package(copied, second), result)
            self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_missing_material_or_symlink_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            seed = work/"seed.zip"
            package(ROOT, seed)
            with ZipFile(seed) as archive:
                archive.extractall(work)
            source = work/PREFIX
            prior = work/"current.zip"
            prior.write_bytes(b"existing")
            guide = source/"README.md"
            guide.unlink()
            with self.assertRaises(ValueError):
                package(source, prior)
            guide.symlink_to(ROOT/"README.md")
            with self.assertRaises(ValueError):
                package(source, prior)
            self.assertEqual(prior.read_bytes(), b"existing")

    def test_skill_resource_subdirectories_are_part_of_the_submission(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            seed = work/"seed.zip"
            package(ROOT, seed)
            with ZipFile(seed) as archive:
                archive.extractall(work)
            source = work/PREFIX
            resource = Path("skills/opentenbase-ops/references/运维/步骤.md")
            (source/resource).parent.mkdir(parents=True)
            (source/resource).write_text("说明")
            (source/resource.parent/".备忘.md").write_text("temporary")
            output = work/"with-reference.zip"
            package(source, output)
            with ZipFile(output) as archive:
                self.assertEqual(archive.read(f"{PREFIX}/{resource}").decode(), "说明")
                self.assertFalse(any(".备忘" in name for name in archive.namelist()))

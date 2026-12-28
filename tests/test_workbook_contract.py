"""Offline contract regressions. Synthetic sheets only. No model or evaluation."""
import io
from pathlib import Path
import tempfile
import unittest
import zipfile

from workbook_contract import resolve_task, template_map


class Assignment(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.space = Path(folder.name)
        self.root = self.space / "project area"
        self.output = self.root / "nested" / "delivery" / "work.zip"
        self.source = self.root / "templates" / "table_TEMPLATE.xlsx"
        self.source.parent.mkdir(parents=True)
        self.output.parent.mkdir(parents=True)
        self.brief = "1. " + chr(96) + "table.xlsx" + chr(96)
        (self.root / "task.md").write_text(self.brief)

    def test_ambiguous_sources_never_overwrite(self):
        self.source.touch()
        (self.source.parent / "table.xlsx").touch()
        mapping, problems = template_map(self.root, self.brief)
        self.assertFalse(mapping)
        self.assertTrue(problems)

    def test_root_from_assignment_not_archive_depth(self):
        context = resolve_task(self.output, self.space)
        self.assertEqual(context["root"], str(self.root.resolve()))
        self.assertEqual(context["archive"], str(self.output.resolve()))

    def test_workspace_escape_rejected(self):
        with self.assertRaises(ValueError):
            resolve_task(self.space.parent / "other" / "x.zip", self.space)

    def test_workbooks(self):
        try:
            import openpyxl
            import validate_delivery as v
        except ImportError as exc:
            self.skipTest("needs the task image: " + str(exc))
        book = openpyxl.Workbook()
        book.active.title = "Items"
        book.active.append(["id", "count"])
        book.save(self.source)
        original = self.source.read_bytes()
        resolve_task(self.output, self.space)
        work = self.root / ".ple-work" / "table.xlsx"
        self.assertEqual(work.read_bytes(), original)
        v.stage(self.root, self.output, self.brief)
        self.assertFalse(self.output.exists())
        book.active.append(["part", 3])
        book.save(work)
        resolve_task(self.output, self.space)
        v.stage(self.root, self.output, self.brief)
        good = self.output.read_bytes()
        with zipfile.ZipFile(self.output) as archive:
            saved = openpyxl.load_workbook(io.BytesIO(archive.read("table.xlsx")))
            self.assertEqual(saved["Items"]["B2"].value, 3)
        for field in ("name", "header"):
            bad = openpyxl.load_workbook(work)
            if field == "name":
                bad.active.title = "Replacement"
            else:
                bad.active["A1"] = "new_id"
            buf = io.BytesIO()
            bad.save(buf)
            candidate = self.root / "broken.zip"
            with zipfile.ZipFile(candidate, "w") as z:
                z.writestr("table.xlsx", buf.getvalue())
            self.assertEqual(v.consider(self.root, self.output, candidate, self.brief, ""),
                             "template header or sheet mismatch")
            self.assertEqual(self.output.read_bytes(), good)
            self.output.write_bytes(candidate.read_bytes())
            self.assertEqual(v.recover_staged(self.root, self.output, self.brief), ["table.xlsx"])
            self.assertEqual(v.members(self.output)["table.xlsx"], work.read_bytes())
            self.output.write_bytes(good)
        self.assertEqual(self.source.read_bytes(), original)

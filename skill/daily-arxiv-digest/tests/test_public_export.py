"""A private Git tree never becomes the public working tree."""
from pathlib import Path
import shutil
import tempfile
import unittest

from test_publication import d, git
from export_public import export_public, reader_digest


class PublicExportTests(unittest.TestCase):
    def test_reader_output_contains_only_the_committed_edition_and_release(self):
        with tempfile.TemporaryDirectory() as td:
            private, public = Path(td) / "private", Path(td) / "public"
            private.mkdir()
            git(private, "init", "-b", "main")
            d.atomic_write_text(private / ".gitattributes", "* text=auto eol=lf\n")
            for path in ("README.md", "LICENSE", ".gitignore", ".github/workflows/tests.yml"):
                d.atomic_write_text(private / path, "Fixture\n")
            shutil.copytree(Path(__file__).parents[1], private / "skill/daily-arxiv-digest",
                            ignore=shutil.ignore_patterns("node_modules", "__pycache__"))
            digest = "digests/2026-09-29/README.md"
            body = ("# Fixture\n- 筛选记录：[SCREENING.md](SCREENING.md)\n"
                    "> - 🔗 **论文链接**：[Title](https://arxiv.org/abs/2609.00001v1)\n"
                    "> - 📝 **摘要**：Private translation\n\nReader text\n\n![Figure](assets/model.png)\n")
            d.atomic_write_text(private / digest, body)
            for name in ("docs/audit.md", "digests/2026-09-29/SCREENING.md",
                         "digests/2026-09-29/assets/model.png", "runtime/runs/20260929/papers/x/screening.txt"):
                d.atomic_write_text(private / name, "Private evidence")
            d.atomic_write_json(private / "runtime/state.json",
                                {"digested_versions": {"2609.00001v1": {"digest": digest}}})
            git(private, "add", ".")
            git(private, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-m", "Private input")
            d.atomic_write_text(private / digest, "Uncommitted draft")
            export_public(private, public)
            self.assertEqual([public / digest], list((public / "digests").rglob("*.md")))
            self.assertEqual([], list(public.rglob("*.png")))
            for part in ("runtime", "docs", ".git"):
                self.assertFalse((public / part).exists())
            reader = (public / digest).read_text(encoding="utf-8")
            self.assertIn("Reader text", reader)
            self.assertIn("https://arxiv.org/pdf/2609.00001v1", reader)
            self.assertNotIn("Private", reader)
            self.assertNotIn("SCREENING", reader)
            with self.assertRaises(ValueError):
                export_public(private, public)
            d.atomic_write_text(private / digest, body + "\nContact: fixture@example.invalid\n")
            git(private, "add", digest)
            git(private, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-m", "An email in the reader text")
            blocked = Path(td) / "blocked"
            with self.assertRaisesRegex(ValueError, "email"):
                export_public(private, blocked)
            self.assertFalse(blocked.exists())

    def test_weekly_figure_has_a_versioned_link_and_unknown_formats_stop_export(self):
        self.assertIn("arxiv.org/pdf/2609.00001v1", reader_digest("![Diagram](assets/2609.00001v1-chart.png)"))
        with self.assertRaises(ValueError):
            reader_digest("![Diagram](assets/unknown.png)")
        with self.assertRaises(ValueError):
            reader_digest("![Diagram](https://example.invalid/foreign.png)")

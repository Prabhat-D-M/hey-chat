"""No real desktop or home access. All operations use fresh synthetic trees."""
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

from heychat import file_control as files
from heychat.realtime import Cancelled


class FileTools(unittest.TestCase):
    def setUp(self):
        store = tempfile.TemporaryDirectory()
        self.addCleanup(store.cleanup)
        self.home = Path(store.name)
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.app = self.enterContext(patch.object(files.Gio.AppInfo, "get_default_for_type"))
        for root in files.FOLDERS:
            (self.home / root).mkdir()
        self.source = self.home / "Downloads"
        self.dest = self.home / "Documents"
        self.review = Mock()
        self.cancelled = Event()

    def run_tool(self, name, **args):
        return files.perform(name, args, self.review, self.cancelled)

    def test_voice_commands(self):
        for text, expected in [
            ("Please organize my Downloads by file type.", ("organize_files", {"folder": "Downloads"})),
            ("List files in my desktop folder", ("list_files", {"folder": "Desktop"})),
            ("Search Downloads for report", ("search_files", {"folder": "Downloads", "query": "report"})),
            ("Find report in Downloads", ("search_files", {"folder": "Downloads", "query": "report"})),
            ("Find my folder called Trip", ("search_files", {"folder": "all", "query": "Trip"})),
            ("Make a folder on Desktop named Photos", ("create_folder", {"path": "Desktop/Photos"})),
            ("Rename x.pdf to y.pdf in Documents", ("rename_item", {"path": "Documents/x.pdf", "new_name": "y.pdf"})),
            ("Open the file named Tax dot PDF from Documents", ("open_item", {"path": "Documents/Tax.pdf"})),
            ("Make a folder called Trip Photos in Pictures", ("create_folder", {"path": "Pictures/Trip Photos"})),
            ("Move abc from Documents to Music", ("move_item", {"path": "Documents/abc", "destination": "Music"})),
            ("Copy abc from Documents to Music", ("copy_item", {"path": "Documents/abc", "destination": "Music"})),
            ("Rename abc on Desktop to xyz", ("rename_item", {"path": "Desktop/abc", "new_name": "xyz"})),
        ]:
            self.assertEqual(files.parse(text), expected)
        for text in ["Open YouTube in Brave", "Delete Downloads", "I said organize downloads",
                     "Organize Downloads except yesterday's files", "move my files", "Open Brave"]:
            self.assertIsNone(files.parse(text))

    def test_list_search_names_only(self):
        project = self.dest / "Spring"
        project.mkdir()
        (project / "Invoice.pdf").write_text("private contents")
        (self.dest / "credentials.txt").touch()
        (self.dest / "private-key.txt").touch()
        (self.dest / ".secret").mkdir()
        (self.dest / "login.pem").touch()
        (self.dest / "alias").symlink_to(project)
        os.mkfifo(self.dest / "pipe")
        self.assertEqual(self.run_tool("list_files", folder="Documents"), "Spring/")
        self.assertEqual(self.run_tool("search_files", folder="all", query="invoice"),
                         "Documents/Spring/Invoice.pdf")
        self.review.assert_not_called()
        for i in range(14):
            (self.source / f"visible-{i}").touch()
        answer = self.run_tool("list_files", folder="Downloads")
        self.assertEqual(answer.count("visible"), 12)
        self.assertIn("Partial", answer)

    def test_scope_and_unsafe_items(self):
        ordinary = self.dest / "known.txt"
        ordinary.touch()
        (self.source / "escape").symlink_to(self.dest)
        (self.source / "linked.txt").symlink_to(ordinary)
        (self.source / "hard.txt").hardlink_to(ordinary)
        (self.source / "unsafe.pdf").touch(mode=0o700)
        for name in ["../Documents", ".ssh", "a\nb", "api_key.txt", "id_rsa", "private.pem",
                     "Passwords.xlsx", "auth.json", "linked.txt", "hard.txt", "escape", "unsafe.pdf"]:
            self.run_tool("open_item", path="Downloads/" + name)
        for path in ["/etc", "../etc", "Downloads/escape/file", "Downloads//file",
                     "Downloads/../Documents/file", "Downloads/.hidden", "Downloads/file.desktop"]:
            self.run_tool("create_folder", path=path)
        self.run_tool("move_item", path="Downloads", destination="Documents")
        self.run_tool("organize_files", folder="../etc")
        self.run_tool("list_files", folder="Documents", extra=True)
        self.review.assert_not_called()
        self.app.assert_not_called()
        self.assertFalse((self.dest / "file").exists())
        self.assertTrue(self.source.is_dir())

    def test_open_document(self):
        (self.dest / "Report.PDF").touch()
        self.assertIn("Opening", self.run_tool("open_item", path="Documents/report.pdf"))
        self.review.assert_called_once_with("Open file?\nDocuments/Report.PDF")
        self.app.return_value.launch.assert_called_once()
        self.assertEqual(self.app.return_value.launch.call_args.args[0][0].get_path(),
                         str(self.dest / "Report.PDF"))

    def test_confirmation_and_cancel(self):
        (self.source / "book.pdf").touch()
        self.review.side_effect = Cancelled()
        for command in ["Open book dot pdf in Downloads", "Rename book.pdf in Downloads to a.pdf",
                        "Organize Downloads", "Make a folder called Spring in Downloads",
                        "Copy book.pdf from Downloads to Documents", "Move book.pdf from Downloads to Documents"]:
            name, args = files.parse(command)
            with self.assertRaises(Cancelled):
                self.run_tool(name, **args)
        self.assertEqual(list(self.source.iterdir()), [self.source / "book.pdf"])
        self.assertFalse(list(self.dest.iterdir()))
        self.app.assert_not_called()
        self.review.side_effect = lambda _: self.cancelled.set()
        with self.assertRaises(Cancelled):
            self.run_tool("create_folder", path="Documents/no")
        self.assertFalse((self.dest / "no").exists())
        with self.assertRaises(Cancelled):
            self.run_tool("list_files", folder="Documents")

    def test_file_and_folder_operations(self):
        self.run_tool("create_folder", path="Downloads/Trip")
        folder = self.source / "Trip"
        (folder / "photo.jpg").write_bytes(b"abc")
        self.run_tool("copy_item", path="Downloads/Trip", destination="Pictures")
        self.assertEqual((self.home / "Pictures/Trip/photo.jpg").read_bytes(), b"abc")
        self.assertTrue((folder / "photo.jpg").exists())
        self.run_tool("move_item", path="Downloads/Trip", destination="Documents")
        self.assertFalse(folder.exists())
        self.run_tool("rename_item", path="Documents/Trip/photo.jpg", new_name="beach.jpg")
        self.assertEqual((self.dest / "Trip/beach.jpg").read_bytes(), b"abc")
        self.run_tool("copy_item", path="Documents/Trip/beach.jpg", destination="Desktop")
        self.assertEqual((self.home / "Desktop/beach.jpg").read_bytes(), b"abc")
        self.run_tool("rename_item", path="Desktop/beach.jpg", new_name="run.desktop")
        self.assertFalse((self.home / "Desktop/run.desktop").exists())

    def test_atomic_collision_after_confirmation(self):
        (self.source / "book.pdf").write_text("original")
        for name in ["copy_item", "move_item"]:
            target = self.dest / "book.pdf"
            self.review.side_effect = lambda _: target.write_text("keep")
            result = self.run_tool(name, path="Downloads/book.pdf", destination="Documents")
            self.assertIn("already exists", result)
            self.assertEqual(target.read_text(), "keep")
            self.assertEqual((self.source / "book.pdf").read_text(), "original")
            self.assertEqual(list(self.dest.iterdir()), [target])
            target.unlink()

    def test_hidden_or_linked_descendants_and_recursion(self):
        folder = self.source / "Trip"
        folder.mkdir()
        (folder / ".hidden").touch()
        for op in ("move_item", "copy_item"):
            self.run_tool(op, path="Downloads/Trip", destination="Documents")
            self.run_tool(op, path="Downloads/Trip", destination="Downloads/Trip")
        self.review.assert_not_called()
        self.assertTrue((folder / ".hidden").is_file())
        self.assertFalse((self.dest / "Trip").exists())

    def test_change_during_confirmation(self):
        item = self.source / "book.pdf"
        item.touch()
        self.review.side_effect = lambda _: item.write_bytes(b"new")
        self.run_tool("move_item", path="Downloads/book.pdf", destination="Documents")
        self.assertTrue(item.is_file())
        self.assertFalse((self.dest / "book.pdf").exists())

        def replace(_):
            self.dest.rename(self.home / "Original")
            self.dest.symlink_to(self.home / "Desktop")
        self.review.side_effect = replace
        self.run_tool("copy_item", path="Downloads/book.pdf", destination="Documents")
        self.assertFalse((self.home / "Desktop/book.pdf").exists())
        self.assertFalse((self.home / "Original/book.pdf").exists())

    def test_root_replaced_with_symlink(self):
        (self.source / "book.pdf").touch()

        def replace(_):
            self.source.rename(self.home / "Previous")
            self.source.symlink_to(self.dest)
        self.review.side_effect = replace
        self.run_tool("organize_files", folder="Downloads")
        self.run_tool("open_item", path="Downloads")
        self.run_tool("create_folder", path="Downloads/Spring")
        self.app.assert_not_called()
        self.assertTrue((self.home / "Previous/book.pdf").exists())
        self.assertFalse(list(self.dest.iterdir()))

    def test_large_copy_and_long_review_rejected(self):
        large = self.source / "sample.bin"
        with large.open("wb") as f:
            f.truncate(2**30 + 1)
        self.run_tool("copy_item", path="Downloads/sample.bin", destination="Documents")
        self.run_tool("create_folder", path="Documents/" + "a" * 100)
        self.review.assert_not_called()
        self.assertFalse(list(self.dest.iterdir()))

    def test_cancel_copy_before_publication(self):
        (self.source / "file.txt").write_text("sample")
        real_fdopen = os.fdopen

        def cancel(fd, mode):
            if mode == "wb":
                self.cancelled.set()
            return real_fdopen(fd, mode)

        with patch.object(os, "fdopen", side_effect=cancel):
            with self.assertRaises(Cancelled):
                self.run_tool("copy_item", path="Downloads/file.txt", destination="Documents")
        self.assertFalse(list(self.dest.iterdir()))
        self.assertEqual((self.source / "file.txt").read_text(), "sample")

    def test_ambiguous_capitalization(self):
        (self.source / "Art.pdf").touch()
        (self.source / "ART.pdf").touch()
        self.run_tool("open_item", path="Downloads/art.pdf")
        self.review.assert_not_called()
        self.app.assert_not_called()

    def test_organize_preview_and_collisions(self):
        (self.source / "Images").mkdir()
        (self.source / "Images/a.jpg").write_text("keep")
        for name in ["a.jpg", "b.jpg", "notes.pdf", "credentials.pdf", "other.xyz", "tune.mp3"]:
            (self.source / name).touch()
        answer = self.run_tool("organize_files", folder="Downloads")
        self.assertIn("Organized 3", answer)
        prompt = self.review.call_args.args[0]
        for pair in ["b.jpg → Images/", "notes.pdf → Documents/", "tune.mp3 → Audio/"]:
            self.assertIn(pair, prompt)
        self.assertEqual((self.source / "Images/a.jpg").read_text(), "keep")
        self.assertTrue((self.source / "a.jpg").exists())
        self.assertTrue((self.source / "credentials.pdf").exists())
        self.assertTrue((self.source / "other.xyz").exists())
        self.assertTrue((self.source / "Documents/notes.pdf").exists())

    def test_organize_bulk(self):
        for i in range(15):
            (self.source / f"file{i}.pdf").touch()
        self.run_tool("organize_files", folder="Downloads")
        prompt = self.review.call_args.args[0]
        self.assertIn("Documents (15) → Downloads/Documents/", prompt)
        self.assertLessEqual(len(prompt.splitlines()), 8)
        self.assertTrue(all(len(line) <= 64 for line in prompt.splitlines()))
        self.assertEqual(len(list((self.source / "Documents").iterdir())), 15)

    def test_organize_skips_unsafe_category(self):
        (self.source / "Images").symlink_to(self.dest)
        (self.source / "image.jpg").touch()
        (self.source / "book.pdf").touch()
        answer = self.run_tool("organize_files", folder="Downloads")
        self.assertIn("Organized 1 file", answer)
        self.assertTrue((self.source / "image.jpg").exists())
        self.assertTrue((self.source / "Documents/book.pdf").exists())
        self.assertFalse(list(self.dest.iterdir()))

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shorts_generator import machine_setup
from shorts_generator.config import resolve_clip_output_dir, windows_style_path
from shorts_generator.machine_setup import PROJECT_ROOT


class OutputPathTests(unittest.TestCase):
    def test_windows_drive_paths_are_recognized(self):
        self.assertTrue(windows_style_path(r"D:\Youtube Clips"))
        self.assertTrue(windows_style_path("D:/Youtube Clips"))
        self.assertTrue(windows_style_path("/opt/RiSoCa-Clipper-source/D:\\Youtube Clips"))
        self.assertFalse(windows_style_path("/workspace/risoca-ai/output"))

    def test_linux_does_not_join_a_windows_path_onto_the_repo(self):
        if os.name == "nt":
            self.skipTest("PosixPath cannot be constructed on Windows")
        with tempfile.TemporaryDirectory() as temp:
            volume = Path(temp) / "risoca-ai"
            volume.mkdir()
            with patch.object(machine_setup, "PERSISTENT_ROOT", volume):
                resolved = resolve_clip_output_dir(r"D:\Youtube Clips")
                joined = resolve_clip_output_dir("/opt/RiSoCa-Clipper-source/D:\\Youtube Clips")
            self.assertEqual(resolved, (volume / "output").resolve())
            self.assertEqual(joined, (volume / "output").resolve())

    def test_linux_without_the_runpod_volume_saves_beside_the_project(self):
        if os.name == "nt":
            self.skipTest("PosixPath cannot be constructed on Windows")
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(machine_setup, "PERSISTENT_ROOT", Path(temp) / "missing"):
                resolved = resolve_clip_output_dir("")
            self.assertEqual(resolved.name, "Youtube-Clip")
            self.assertEqual(resolved.parent, PROJECT_ROOT.parent)

    def test_windows_default_is_youtube_clip_on_the_project_drive_outside_the_project(self):
        if os.name != "nt":
            self.skipTest("drive paths resolve only on Windows")
        resolved = resolve_clip_output_dir("")
        self.assertEqual(resolved.name, "Youtube-Clip")
        self.assertEqual(resolved.drive, PROJECT_ROOT.drive)
        self.assertFalse(resolved.is_relative_to(PROJECT_ROOT))

    def test_linux_keeps_an_explicit_absolute_path(self):
        if os.name == "nt":
            self.skipTest("PosixPath cannot be constructed on Windows")
        resolved = resolve_clip_output_dir("/workspace/risoca-ai/output")
        self.assertEqual(resolved.as_posix(), "/workspace/risoca-ai/output")

    def test_windows_keeps_a_drive_path(self):
        if os.name != "nt":
            self.skipTest("drive paths resolve only on Windows")
        resolved = resolve_clip_output_dir(r"D:\Youtube Clips")
        self.assertEqual(resolved.drive, "D:")


if __name__ == "__main__":
    unittest.main()

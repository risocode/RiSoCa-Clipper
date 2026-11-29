import os
import unittest

from shorts_generator.config import resolve_clip_output_dir, windows_style_path


class OutputPathTests(unittest.TestCase):
    def test_windows_drive_paths_are_recognized(self):
        self.assertTrue(windows_style_path(r"D:\Youtube Clips"))
        self.assertTrue(windows_style_path("D:/Youtube Clips"))
        self.assertTrue(windows_style_path("/opt/RiSoCa-Clipper-source/D:\\Youtube Clips"))
        self.assertFalse(windows_style_path("/workspace/risoca-ai/output"))

    def test_linux_does_not_join_a_windows_path_onto_the_repo(self):
        if os.name == "nt":
            self.skipTest("PosixPath cannot be constructed on Windows")
        resolved = resolve_clip_output_dir(r"D:\Youtube Clips")
        joined = resolve_clip_output_dir("/opt/RiSoCa-Clipper-source/D:\\Youtube Clips")
        self.assertEqual(resolved.as_posix(), "/workspace/risoca-ai/output")
        self.assertEqual(joined.as_posix(), "/workspace/risoca-ai/output")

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

import tarfile
import unittest

from build_overlay import ARCHIVE, HERE, PACKAGE, SHA_FILE, checksums


class OverlayTest(unittest.TestCase):
    """apply.sh installs from the archive, so it must hold the overlay folder exactly."""

    def test_checksums_match_the_overlay_folder(self):
        self.assertEqual(SHA_FILE.read_bytes(), checksums(), "Run build_overlay.py after editing overlay/.")

    def test_archive_matches_the_folder(self):
        with tarfile.open(ARCHIVE) as tar:
            members = tar.getmembers()
            self.assertEqual([m.name + "/" if m.isdir() else m.name for m in members], list(PACKAGE))
            for member in members:
                if member.isfile():
                    self.assertEqual(tar.extractfile(member).read(), (HERE / member.name).read_bytes(),
                                     f"{member.name} is stale; run build_overlay.py.")
            self.assertTrue(tar.getmember("apply.sh").mode & 0o111)


if __name__ == "__main__":
    unittest.main()

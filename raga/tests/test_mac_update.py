import os
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest.mock import patch

from raga.desktop import mac_update


@unittest.skipUnless(sys.platform == "darwin", "requires Darwin directory exchange")
class MacUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.app = root / "Applications/Raga.app"
        self.build = root / "build/Raga.app"
        self.contents = self.build / "Contents"
        self.contents.mkdir(parents=True)
        self.info = self.contents / "Info.plist"
        self.write_info(mac_update.IDENTIFIER)
        (self.contents / "version").write_text("original")
        # Use real ditto and renamex_np. Only the signature check needs a fixture.
        import subprocess
        run = subprocess.run

        def check(command, **kwargs):
            if command[0] != "/usr/bin/codesign":
                return run(command, **kwargs)

        mock = patch("raga.desktop.mac_update.subprocess.run", side_effect=check)
        mock.start()
        self.addCleanup(mock.stop)

    def write_info(self, name):
        self.info.write_bytes(plistlib.dumps({
            "CFBundleIdentifier": name, "CFBundleExecutable": "raga"
        }))

    def test_downgrade_and_stale_bundle_guard(self):
        with self.assertRaises(ValueError):
            mac_update.guard({"revision": "", "modules": ["Perform"]},
                             {"revision": "", "modules": []})
        with patch.dict(os.environ, {"CARGO_BUILD_TARGET": "another-target"}):
            with self.assertRaises(ValueError):
                mac_update.main("node", "cli")

    def test_first_install_and_update_preserve_app_directory(self):
        mac_update.publish(self.build, self.app)
        inode = self.app.stat().st_ino
        (self.contents / "version").write_text("new")
        mac_update.publish(self.build, self.app)
        self.assertEqual(inode, self.app.stat().st_ino)
        self.assertEqual((self.app / "Contents/version").read_text(), "new")
        self.assertEqual(list(self.app.parent.iterdir()), [self.app])

    def test_unrelated_install_and_symlinks_are_never_replaced(self):
        self.write_info("example.unrelated")
        self.app.mkdir(parents=True)
        self.contents.rename(self.app / "Contents")
        self.contents.mkdir()
        self.write_info(mac_update.IDENTIFIER)
        with self.assertRaises(ValueError):
            mac_update.publish(self.build, self.app)
        link = self.app.parent / "alias.app"
        link.symlink_to(self.app)
        with self.assertRaises(ValueError):
            mac_update.publish(self.build, link)
        self.assertTrue(link.is_symlink())

    def test_failed_post_install_check_restores_old_contents(self):
        mac_update.publish(self.build, self.app)
        (self.contents / "version").write_text("new")
        with patch("raga.desktop.mac_update.verify", side_effect=[None, None, None, ValueError()]):
            with self.assertRaises(ValueError):
                mac_update.publish(self.build, self.app)
        self.assertEqual((self.app / "Contents/version").read_text(), "original")

    def test_failed_build_removes_partial_output_and_preserves_install(self):
        target = self.build.parent / "target"
        bundle = target / "release/bundle/macos/Raga.app"
        mac_update.publish(self.build, self.app)

        def fail(*args, **kwargs):
            bundle.mkdir(parents=True)
            raise OSError("build failed")

        with patch.dict(os.environ, {"RAGA_APPLICATIONS_DIR": str(self.app.parent),
                                     "CARGO_TARGET_DIR": str(target)}), \
             patch("raga.desktop.mac_update.check_installed"), patch("raga.desktop.mac_update.provenance"), \
             patch("raga.desktop.mac_update.subprocess.run", side_effect=fail):
            with self.assertRaises(OSError):
                mac_update.main("node", "tauri.js")
        self.assertFalse(bundle.exists())
        self.assertEqual((self.app / "Contents/version").read_text(), "original")

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZipFile

from scripts import package


class PackageTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "checkout"
        for name in package.FILES:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((package.ROOT / name).read_bytes())
            target.chmod(0o644)
        for directory in self.root.rglob("*"):
            if directory.is_dir():
                directory.chmod(0o755)
        root = patch.object(package, "ROOT", self.root)
        root.start()
        self.addCleanup(root.stop)
        self.manifest = self.root / ".codex-plugin/plugin.json"
        self.dist = self.root / "dist"
        self.root.chmod(0o755)
        version = json.loads(self.manifest.read_text())["version"]
        self.assertRegex(version, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        self.output = self.dist / f"inkspect-{version}.zip"

    def set_version(self, value):
        manifest = json.loads(self.manifest.read_text())
        manifest["version"] = value
        self.manifest.write_text(json.dumps(manifest))

    def test_shipped_manifest_and_sources_replace_existing_zip(self):
        self.dist.mkdir(mode=0o755)
        self.output.write_bytes(b"old")
        package.main()
        self.assertEqual(list(self.dist.iterdir()), [self.output])
        with ZipFile(self.output) as archive:
            self.assertEqual(archive.namelist(), list(package.FILES))
            self.assertEqual(json.loads(archive.read(".codex-plugin/plugin.json"))["license"], "MIT")
            self.assertIn(b"Permission is hereby granted", archive.read("LICENSE"))
            for name in package.FILES:
                self.assertEqual(archive.read(name), (self.root / name).read_bytes())

    def test_rejects_invalid_versions_before_writing(self):
        for value in ("01.2.3", "1.02.3", "1.2.00", "１.２.３", "1.2", "1.2.3.4", None,
                      "1" * 300 + ".2.3"):
            with self.subTest(version=value):
                self.set_version(value)
                with self.assertRaisesRegex(ValueError, "release version"):
                    package.main()
                self.assertFalse(self.dist.exists())

    def test_oauth_scope_configuration_is_checked_before_publication(self):
        path = self.root / ".mcp.json"
        original = path.read_bytes()
        for field, value in (("defaultScopes", ["fixture"]), ("defaultScopes", None),
                             ("baseScopes", ["reviews.read", "fixture"]), ("oidcEnabled", True),
                             ("authorizationServerBase", "https://example.invalid")):
            with self.subTest(field=field, value=value):
                settings = json.loads(original)
                auth = settings["mcpServers"]["inkspect"]["extensions"]["com.openai"]["auth"]
                if value is None:
                    del auth[field]
                else:
                    auth[field] = value
                path.write_text(json.dumps(settings))
                with self.assertRaisesRegex(ValueError, "Incorrect"):
                    package.main()
                self.assertFalse(self.dist.exists())
        path.write_bytes(original)
        package.main()
        previous = self.output.read_bytes()
        settings = json.loads(original)
        settings["mcpServers"]["inkspect"]["extensions"]["com.openai"]["auth"]["defaultScopes"] = ["fixture"]
        path.write_text(json.dumps(settings))
        with self.assertRaisesRegex(ValueError, "Incorrect access"):
            package.main()
        self.assertEqual(self.output.read_bytes(), previous)

    def test_display_fields_must_be_nonblank_strings(self):
        original = self.manifest.read_bytes()
        for field in ("displayName", "shortDescription", "longDescription"):
            for value in (["fixture"], {"text": "fixture"}, None, "  "):
                with self.subTest(field=field, value=value):
                    manifest = json.loads(original)
                    manifest["interface"][field] = value
                    self.manifest.write_text(json.dumps(manifest))
                    with self.assertRaisesRegex(ValueError, field):
                        package.main()
                    self.assertFalse(self.dist.exists())
        self.manifest.write_bytes(original)
        package.main()
        self.assertTrue(self.output.is_file())

    def test_zip_name_boundary(self):
        longest = "1" * (255 - len("inkspect-.2.3.zip")) + ".2.3"
        self.set_version("1" + longest)
        with self.assertRaisesRegex(ValueError, "release version"):
            package.main()
        self.assertFalse(self.dist.exists())
        self.dist.mkdir(mode=0o700)
        limit = os.pathconf(self.dist, "PC_NAME_MAX")
        boundary = min(255, limit) if limit != -1 else 255
        longest = "1" * (boundary - len("inkspect-.2.3.zip")) + ".2.3"
        self.set_version(longest)
        package.main()
        self.assertTrue((self.dist / f"inkspect-{longest}.zip").is_file())

    def test_short_output_directory_limit_is_checked_before_writing(self):
        self.set_version("1" * 50 + ".2.3")
        with patch.object(os, "fpathconf", return_value=40), patch.object(package, "write_archive") as write:
            with self.assertRaisesRegex(ValueError, "directory limit"):
                package.main()
            write.assert_not_called()
        self.assertEqual(list(self.dist.iterdir()), [])

    def test_source_replaced_by_link_at_open_is_rejected(self):
        outside = self.root.parent / "fixture"
        outside.write_bytes(b"outside")
        source = self.root / "README.md"
        original_open = os.open

        def open_source(path, flags, *args, **kwargs):
            if path == source.name:
                source.unlink()
                source.symlink_to(outside)
            return original_open(path, flags, *args, **kwargs)

        with patch.object(os, "open", side_effect=open_source):
            with self.assertRaises(OSError):
                package.main()
        self.assertTrue(source.is_symlink())
        self.assertFalse(self.dist.exists())

    def test_untrusted_source_components_are_rejected(self):
        for name in ("skills", "skills/inkspect-reviews", "skills/inkspect-reviews/SKILL.md", "assets/icon.png"):
            path = self.root / name
            mode = stat.S_IMODE(path.stat().st_mode)
            for extra in (stat.S_IWGRP, stat.S_IWOTH):
                with self.subTest(path=name, extra=extra):
                    path.chmod(mode | extra)
                    try:
                        with self.assertRaisesRegex(ValueError, "Untrusted"):
                            package.main()
                        self.assertFalse(self.dist.exists())
                    finally:
                        path.chmod(mode)

    def test_linked_source_directory_is_rejected(self):
        source = self.root / "skills/inkspect-reviews"
        outside = self.root.parent / "other"
        source.rename(outside)
        source.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            package.main()
        self.assertFalse(self.dist.exists())

    def test_non_regular_source_is_rejected(self):
        source = self.root / "README.md"
        source.unlink()
        source.mkdir()
        with self.assertRaisesRegex(ValueError, "regular file"):
            package.main()
        self.assertFalse(self.dist.exists())

    def test_new_dist_is_private_even_with_permissive_umask(self):
        previous = os.umask(0)
        try:
            package.main()
        finally:
            os.umask(previous)
        self.assertEqual(stat.S_IMODE(self.dist.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)

    def test_restrictive_umask_still_publishes_owner_readable_archive(self):
        previous = os.umask(0o400)
        try:
            package.main()
            self.assertEqual(os.umask(0o400), 0o400)
            self.assertEqual(stat.S_IMODE(self.dist.stat().st_mode), 0o700)
            self.dist.chmod(0o755)
            package.main()
            self.assertEqual(os.umask(0o400), 0o400)
            self.assertEqual(stat.S_IMODE(self.dist.stat().st_mode), 0o755)
        finally:
            os.umask(previous)
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        with ZipFile(self.output) as archive:
            self.assertIsNone(archive.testzip())

    def test_untrusted_checkout_is_rejected_before_dist_creation(self):
        self.root.chmod(0o775)
        with self.assertRaisesRegex(ValueError, "Untrusted"):
            package.main()
        self.assertFalse(self.dist.exists())
        self.root.chmod(0o755)
        with patch.object(os, "geteuid", return_value=self.root.stat().st_uid + 1):
            with self.assertRaisesRegex(ValueError, "Untrusted"):
                package.main()
        self.assertFalse(self.dist.exists())

    def test_unsafe_dist_never_creates_or_overwrites_an_archive(self):
        self.dist.mkdir()
        for mode in (0o775, 0o757):
            with self.subTest(mode=mode):
                self.dist.chmod(mode)
                with self.assertRaisesRegex(ValueError, "Untrusted"):
                    package.main()
                self.assertEqual(list(self.dist.iterdir()), [])
                self.output.write_bytes(b"old")
                with patch.object(package, "write_archive") as write:
                    with self.assertRaisesRegex(ValueError, "Untrusted"):
                        package.main()
                    write.assert_not_called()
                self.assertEqual(self.output.read_bytes(), b"old")
                self.assertEqual(list(self.dist.iterdir()), [self.output])
                self.output.unlink()

    @skipUnless(sys.platform == "darwin", "macOS extended ACL")
    def test_macos_extended_acl_is_rejected_even_with_private_mode(self):
        self.dist.mkdir(mode=0o700)
        subprocess.run(["/bin/chmod", "+a", "everyone allow add_file", str(self.dist)], check=True)
        with self.assertRaisesRegex(ValueError, "Untrusted"):
            package.main()
        self.assertEqual(list(self.dist.iterdir()), [])

    def test_linked_dist_is_rejected(self):
        outside = self.root.parent / "other"
        outside.mkdir()
        self.dist.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            package.main()
        self.assertEqual(list(outside.iterdir()), [])

    def test_linked_output_is_rejected(self):
        outside = self.root.parent / "other"
        outside.write_bytes(b"unchanged")
        self.dist.mkdir(mode=0o755)
        self.output.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "regular ZIP"):
            package.main()
        self.assertEqual(outside.read_bytes(), b"unchanged")
        self.assertTrue(self.output.is_symlink())

    def test_verification_failure_preserves_previous_zip_and_cleans_up(self):
        self.dist.mkdir(mode=0o755)
        self.output.write_bytes(b"old")
        with patch.object(ZipFile, "testzip", return_value="README.md"):
            with self.assertRaisesRegex(ValueError, "Invalid ZIP"):
                package.main()
        self.assertEqual(self.output.read_bytes(), b"old")
        self.assertEqual(list(self.dist.iterdir()), [self.output])

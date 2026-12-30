import unittest

from font_updater import DOWNLOAD_URL, URL, UpdateInfo, parse_release


def release(build, digest="sha256:" + "a" * 64, url=DOWNLOAD_URL):
    return {
        "tag_name": "test-updater-0.0.1" if "test-updater-0.0.1" in DOWNLOAD_URL else "latest",
        "body": f"Windows x64 build {build} from main (abc123).",
        "assets": [{"name": "FontStudio.exe", "browser_download_url": url, "digest": digest}],
    }


class ReleaseParsingTests(unittest.TestCase):
    def test_newer_build_detected(self):
        self.assertEqual(parse_release(release(50), 49), UpdateInfo(50, DOWNLOAD_URL, "a" * 64))

    def test_same_or_older_build_ignored(self):
        self.assertIsNone(parse_release(release(49), 49))
        self.assertIsNone(parse_release(release(48), 49))

    def test_rejects_wrong_tag(self):
        data = release(50)
        data["tag_name"] = "build-50"
        with self.assertRaises(ValueError):
            parse_release(data, 49)

    def test_rejects_missing_asset_or_wrong_url(self):
        data = release(50)
        data["assets"] = []
        with self.assertRaises(ValueError):
            parse_release(data, 49)
        with self.assertRaises(ValueError):
            parse_release(release(50, url="https://example.com/FontStudio.exe"), 49)

    def test_rejects_missing_or_invalid_digest(self):
        for digest in ("", "sha256:1234"):
            with self.assertRaises(ValueError):
                parse_release(release(50, digest=digest), 49)

    def test_download_url_alias_matches_runtime_url(self):
        self.assertEqual(DOWNLOAD_URL, URL)

    def test_rejects_non_dictionary_release(self):
        with self.assertRaises(ValueError):
            parse_release(None, 49)
        data = release(50)
        data["assets"] = None
        with self.assertRaises(ValueError):
            parse_release(data, 49)

    def test_rejects_missing_build_number(self):
        data = release(50)
        data["body"] = "Latest Font Studio release"
        with self.assertRaises(ValueError):
            parse_release(data, 49)


if __name__ == "__main__":
    unittest.main()

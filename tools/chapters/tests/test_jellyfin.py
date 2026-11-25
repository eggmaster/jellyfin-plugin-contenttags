import socket
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from contenttags_chapters.jellyfin import (
    ApiError, Item, JellyfinClient, SettingsError, is_in, load_settings, map_path, parse_path_map, unmap_path,
)
from tests.fakes import FakeJellyfin

HOME = Path.home()
ID1, ID2, UNKNOWN = "1" * 32, "2" * 32, "f" * 32
ITEMS = {ID1: Item(ID1, "One", "/media/videos/one.mp4"), ID2: Item(ID2, "Two", "/media/other/two.mp4")}


def write_env(text: str) -> Path:
    tmp = tempfile.NamedTemporaryFile("w", suffix=".env", delete=False)
    tmp.write(text)
    tmp.close()
    return Path(tmp.name)


def closed_port_url() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


class SettingsTests(unittest.TestCase):
    def test_load_settings_defaults(self):
        settings = load_settings(write_env("JELLYFIN_API_KEY=abc\n"))
        self.assertEqual(settings.url, "http://127.0.0.1:8096")
        self.assertEqual(settings.api_key, "abc")
        self.assertEqual(settings.path_map, [
            ("/media/videos", HOME / "jelly/videos"), ("/media/other", HOME / "jelly/videos-other"),
            ("/media/supercuts", HOME / "jelly/supercuts")])
        self.assertEqual(settings.supercuts_dir, HOME / "jelly/supercuts")
        self.assertEqual(settings.db_path, HOME / "jelly/config/data/contenttags/contenttags.db")
        self.assertEqual(settings.tmp_dir, HOME / "jelly/.chapters-tmp")

    def test_load_settings_overrides_and_comments(self):
        settings = load_settings(write_env(
            '# my settings\n\nJELLYFIN_URL="http://host:1"\nJELLYFIN_API_KEY=abc\n'
            'CHAPTERS_PATH_MAP=/m=/srv/m\nCHAPTERS_DB=/x/t.db\nCHAPTERS_TMP=~/scratch\n'))
        self.assertEqual(settings.url, "http://host:1")
        self.assertEqual(settings.path_map, [("/m", Path("/srv/m"))])
        self.assertEqual(settings.db_path, Path("/x/t.db"))
        self.assertEqual(settings.tmp_dir, HOME / "scratch")

    def test_missing_key(self):
        with self.assertRaises(SettingsError):
            load_settings(write_env("JELLYFIN_URL=http://x\n"))

    def test_settings_repr_hides_key(self):
        self.assertNotIn("abc", repr(load_settings(write_env("JELLYFIN_API_KEY=abc\n"))))

    def test_map_path(self):
        path_map = parse_path_map("/media/videos=~/jelly/videos,/media/other=~/jelly/videos-other")
        self.assertEqual(map_path("/media/videos/a b.mp4", path_map), HOME / "jelly/videos/a b.mp4")
        self.assertEqual(map_path("/media/other/c.mp4", path_map), HOME / "jelly/videos-other/c.mp4")
        self.assertIsNone(map_path("/media/videosX/a.mp4", path_map))
        self.assertIsNone(map_path("/other/a.mp4", path_map))

    def test_supercuts_dir_setting(self):
        settings = load_settings(write_env("JELLYFIN_API_KEY=abc\nSUPERCUTS_DIR=~/x\n"))
        self.assertEqual(settings.supercuts_dir, HOME / "x")

    def test_unmap_path(self):
        path_map = [("/media/videos", Path("/h/v"))]
        self.assertEqual(unmap_path(Path("/h/v/a b.mp4"), path_map), "/media/videos/a b.mp4")
        self.assertEqual(unmap_path(Path("/h/v"), path_map), "/media/videos")
        self.assertIsNone(unmap_path(Path("/h/vx/a.mp4"), path_map))
        self.assertIsNone(unmap_path(Path("/other/a.mp4"), path_map))

    def test_is_in(self):
        self.assertTrue(is_in(Path("/a/b/c.mp4"), Path("/a/b")))
        self.assertFalse(is_in(Path("/a/bc/c.mp4"), Path("/a/b")))
        self.assertFalse(is_in(Path("/a/b/../x.mp4"), Path("/a/b")))


class ClientTests(unittest.TestCase):
    def test_items_and_auth(self):
        with FakeJellyfin(ITEMS) as fake:
            items = JellyfinClient(fake.url, fake.key).items([ID1, ID2, UNKNOWN])
        self.assertEqual(items, ITEMS)
        self.assertEqual(len(fake.requests), 1)
        method, path = fake.requests[0]
        query = parse_qs(urlsplit(path).query)
        self.assertEqual(method, "GET")
        self.assertEqual(urlsplit(path).path, "/Items")
        self.assertEqual(query["Ids"], [f"{ID1},{ID2},{UNKNOWN}"])
        self.assertEqual(query["Fields"], ["Path"])

    def test_refresh_query(self):
        with FakeJellyfin(ITEMS) as fake:
            JellyfinClient(fake.url, fake.key).refresh(ID1)
        self.assertEqual(fake.posts(), [
            f"/Items/{ID1}/Refresh?metadataRefreshMode=FullRefresh&imageRefreshMode=Default"
            "&replaceAllMetadata=false&replaceAllImages=false"])

    def test_error_hides_key(self):
        secret = "s3cr3t" * 5
        with FakeJellyfin(ITEMS) as fake:
            with self.assertRaises(ApiError) as caught:
                JellyfinClient(fake.url, secret).items([ID1])
        self.assertIn("401", str(caught.exception))
        self.assertNotIn(secret, str(caught.exception))
        with self.assertRaises(ApiError) as caught:
            JellyfinClient(closed_port_url(), secret).items([ID1])
        self.assertNotIn(secret, str(caught.exception))


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.host = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def fake(self) -> FakeJellyfin:
        fake = FakeJellyfin({})
        fake.library = ("l" * 32, "/media/supercuts", self.host)
        return fake

    def test_library_id_found_and_missing(self):
        with self.fake() as fake:
            client = JellyfinClient(fake.url, fake.key)
            self.assertEqual(client.library_id("/media/supercuts"), "l" * 32)
            self.assertIsNone(client.library_id("/media/other"))

    def test_scan_then_children_lists_new_files(self):
        with self.fake() as fake:
            client = JellyfinClient(fake.url, fake.key)
            self.assertEqual(client.children("l" * 32), {})
            (self.host / "x.mp4").write_bytes(b"")
            client.scan("l" * 32)
            children = client.children("l" * 32)
        self.assertEqual(list(children), ["/media/supercuts/x.mp4"])
        self.assertEqual(children["/media/supercuts/x.mp4"].name, "x")
        scan = [p for p in fake.posts() if p.startswith(f"/Items/{'l' * 32}/Refresh")]
        self.assertEqual(len(scan), 1)
        self.assertEqual(parse_qs(urlsplit(scan[0]).query)["Recursive"], ["true"])
        listing = [p for m, p in fake.requests if m == "GET" and "ParentId" in p][-1]
        query = parse_qs(urlsplit(listing).query)
        self.assertEqual((query["ParentId"], query["Recursive"], query["Fields"]), (["l" * 32], ["true"], ["Path"]))

    def test_scan_delay(self):
        with self.fake() as fake:
            fake.scan_delay = 1
            client = JellyfinClient(fake.url, fake.key)
            (self.host / "x.mp4").write_bytes(b"")
            client.scan("l" * 32)
            self.assertEqual(client.children("l" * 32), {})
            self.assertEqual(list(client.children("l" * 32)), ["/media/supercuts/x.mp4"])

    def test_api_key_not_in_errors(self):
        secret = "s3cr3t" * 5
        with self.fake() as fake:
            fake.fail_refresh = True
            with self.assertRaises(ApiError) as caught:
                JellyfinClient(fake.url, fake.key).scan("l" * 32)
            self.assertIn("500", str(caught.exception))
            with self.assertRaises(ApiError) as caught:
                JellyfinClient(fake.url, secret).library_id("/media/supercuts")
        self.assertNotIn(secret, str(caught.exception))


if __name__ == "__main__":
    unittest.main()

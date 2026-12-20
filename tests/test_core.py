from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from app.jellyfin_client import JellyfinClient
from app.models import (
    SeedrFileItem,
    SeedrTokens,
    build_magnet_link,
    build_movie_folder_name,
    extract_quality,
    extract_release_type,
    extract_year,
    format_bytes,
    normalize_title_for_match,
    sanitize_filename,
)
from app.search import search_movies
from app.seedr_client import SeedrClient
from app.storage import SecureStore


class TestModelsAndHelpers(unittest.TestCase):
    def test_magnet_and_formatters(self):
        mag = build_magnet_link("ABCDEF1234", "Inception (2010)")
        self.assertTrue(mag.startswith("magnet:?xt=urn:btih:ABCDEF1234&dn=Inception+%282010%29"))
        self.assertIn("&tr=", mag)
        self.assertEqual(format_bytes(0), "0 B")
        self.assertEqual(format_bytes(1024 * 1024 * 1500), "1.46 GB")
        self.assertEqual(sanitize_filename('Bad:Movie/Name?.mkv'), "Bad_Movie_Name_.mkv")
        self.assertEqual(build_movie_folder_name("Dune: Part Two", 2024), "Dune_ Part Two (2024)")

    def test_extractors_and_title_normalization(self):
        name = "The.Kissing.Booth.2018.1080p.WEBRip.x264-[YTS.AM]"
        self.assertEqual(extract_year(name), 2018)
        self.assertEqual(extract_quality(name), "1080p")
        self.assertEqual(extract_release_type(name), "WEBRip")
        self.assertEqual(
            normalize_title_for_match("The Kissing Booth (2018) [WEBRip] [1080p] [YTS.AM]"),
            normalize_title_for_match("The Kissing Booth"),
        )
        self.assertEqual(
            normalize_title_for_match("hunger games"),
            normalize_title_for_match("Hunger Games"),
        )

    def test_pick_main_video_file(self):
        files = [
            SeedrFileItem(folder_file_id=1, name="sample.mp4", size=10_000_000, play_video=True),
            SeedrFileItem(folder_file_id=2, name="poster.jpg", size=2_000_000_000, play_video=False),
            SeedrFileItem(folder_file_id=3, name="Movie.2024.1080p.mkv", size=1_400_000_000, play_video=True),
        ]
        chosen = SeedrClient.pick_main_video_file(files)
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen.folder_file_id, 3)


class TestStorageAndLocalMatching(unittest.TestCase):
    def test_encrypted_store_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SecureStore(tmp)
            store.save_credentials("user@example.com", "secret-pass", remember=True)
            self.assertEqual(store.load_credentials(), ("user@example.com", "secret-pass"))
            tokens = SeedrTokens(access_token="abc", refresh_token="def", expires_at_ms=9999999999999)
            store.save_tokens(tokens)
            self.assertEqual(store.load_tokens().access_token, "abc")
            # Ensure credentials are not stored as plaintext
            enc_raw = (Path(tmp) / "seedr_creds.enc").read_bytes()
            self.assertNotIn(b"secret-pass", enc_raw)

            store.clear_all_auth(forget_credentials=True)
            self.assertIsNone(store.load_credentials())
            self.assertIsNone(store.load_tokens())

    def test_fs_local_movie_matching(self):
        with tempfile.TemporaryDirectory() as tmp:
            movies = Path(tmp) / "movies"
            (movies / "Iron Man").mkdir(parents=True)
            (movies / "The Kissing Booth (2018) [WEBRip] [1080p] [YTS.AM]").mkdir()
            (movies / "_SeedrLive" / "Temporary Movie (2024)").mkdir(parents=True)

            store = SecureStore(str(Path(tmp) / "data"))
            async def _run():
                async with httpx.AsyncClient() as client:
                    jf = JellyfinClient(client, store, str(movies))
                    entries = jf.scan_local_movies_fs()
                    self.assertTrue(jf.match_in_fs("Iron Man", 2008, entries))
                    self.assertTrue(jf.match_in_fs("The Kissing Booth", 2018, entries))
                    self.assertFalse(jf.match_in_fs("The Kissing Booth", 2020, entries))
                    self.assertFalse(jf.match_in_fs("Temporary Movie", 2024, entries))
                    self.assertFalse(jf.match_in_fs("Interstellar", 2014, entries))

            asyncio.run(_run())


class TestSearchFallback(unittest.TestCase):
    def test_yts_success(self):
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertIn("/api/v2/list_movies.json", str(request.url))
            payload = {
                "status": "ok",
                "data": {
                    "movie_count": 1,
                    "movies": [
                        {
                            "id": 42,
                            "title": "Inception",
                            "year": 2010,
                            "rating": 8.8,
                            "runtime": 148,
                            "torrents": [
                                {
                                    "hash": "1111111111",
                                    "quality": "1080p",
                                    "type": "bluray",
                                    "seeds": 100,
                                    "peers": 20,
                                    "size": "2.40 GB",
                                    "size_bytes": 2_576_980_377,
                                },
                                {
                                    "hash": "2222222222",
                                    "quality": "720p",
                                    "type": "bluray",
                                    "seeds": 50,
                                    "peers": 10,
                                    "size": "1.10 GB",
                                    "size_bytes": 1_181_116_006,
                                },
                            ],
                        }
                    ],
                },
            }
            return httpx.Response(200, json=payload)

        async def _run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                resp = await search_movies(client, "Inception")
                self.assertEqual(resp.used_source.value, "YTS")
                self.assertEqual(len(resp.movies), 1)
                # Under 2GB release sorted first
                self.assertTrue(resp.movies[0].torrents[0].is_under_2gb)
                self.assertEqual(resp.movies[0].torrents[0].quality, "720p")

        asyncio.run(_run())

    def test_fallback_when_yts_fails(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if "apibay.org" in str(request.url):
                return httpx.Response(
                    200,
                    content=json.dumps([
                        {
                            "id": "99",
                            "name": "Example.Movie.2023.1080p.WEB-DL.x264",
                            "info_hash": "abcdef123456",
                            "seeders": "45",
                            "leechers": "12",
                            "size": str(1_500_000_000),
                        }
                    ]),
                    headers={"Content-Type": "application/json"},
                )
            return httpx.Response(503)

        async def _run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                resp = await search_movies(client, "Example Movie")
                self.assertEqual(resp.used_source.value, "Fallback")
                self.assertEqual(len(resp.movies), 1)
                self.assertEqual(resp.movies[0].year, 2023)
                self.assertEqual(resp.movies[0].torrents[0].quality, "1080p")
                self.assertTrue(resp.movies[0].torrents[0].is_under_2gb)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()

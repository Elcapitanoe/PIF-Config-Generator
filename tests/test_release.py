import hashlib
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from pif_generator.models import (
    ChannelReleaseIndex,
    GeneratorMetadata,
    ReleaseIndex,
    ReleaseIndexFile,
    ReleaseMetadata,
)
from pif_generator.release import MonitoredRepo, ReleaseManager


class TestReleaseManager(unittest.TestCase):
    def test_unauthenticated_init(self):
        with patch.dict("os.environ", {}, clear=True):
            manager = ReleaseManager(token=None)
            self.assertIsNone(manager.token)
            self.assertIsNotNone(manager.client)

    def test_publish_requires_token(self):
        with patch.dict("os.environ", {}, clear=True):
            manager = ReleaseManager(token=None)
            with self.assertRaises(ValueError):
                manager.publish_release(target_repo="dummy/repo", files=[])

    def test_publish_requires_artifacts(self):
        manager = ReleaseManager(token="token")
        with self.assertRaisesRegex(ValueError, "At least one artifact"):
            manager.publish_release(target_repo="dummy/repo", files=[])

    def test_check_propagates_unexpected_error(self):
        manager = ReleaseManager(token="token")
        manager.client = MagicMock()
        manager.client.get_repo.side_effect = RuntimeError("GitHub unavailable")

        with (
            TemporaryDirectory() as tmp_dir,
            self.assertRaisesRegex(RuntimeError, "GitHub unavailable"),
        ):
            manager.check_upstream_updates(
                repos=[MonitoredRepo(owner="owner", name="repo", channel="stable")],
                state_dir=Path(tmp_dir),
            )

    @patch("pif_generator.release.datetime")
    def test_publish_uses_tag_as_title(self, mock_datetime):
        mock_datetime.now.return_value = datetime(2026, 10, 23, tzinfo=UTC)
        manager = ReleaseManager(token="token")
        manager.client = MagicMock()
        repo = manager.client.get_repo.return_value
        release = repo.create_git_release.return_value
        release.get_assets.return_value = []

        with TemporaryDirectory() as tmp_dir:
            artifact = Path(tmp_dir) / "stable_komodo.json"
            artifact.write_text("{}", encoding="utf-8")
            manager.publish_release(target_repo="owner/repo", files=[artifact])

        create_call = repo.create_git_release.call_args.kwargs
        self.assertEqual(create_call["tag"], "v26.1023")
        self.assertEqual(create_call["name"], "v26.1023")
        self.assertIn("`v26.1023`", create_call["message"])

    @patch("pif_generator.release.requests.Session.get")
    def test_build_release_index_contains_all_assets_and_device_metadata(self, mock_get):
        manager = ReleaseManager(token="token")
        manager.client = MagicMock()

        komodo_content = (
            b'{"DEVICE":"komodo","MODEL":"Pixel 9 Pro","MANUFACTURER":"Google"}'
        )
        tokay_content = b'{"DEVICE":"tokay","MODEL":"Pixel 8","MANUFACTURER":"Google"}'
        caiman_content = b'{"DEVICE":"caiman","MODEL":"Pixel 9 Pro","MANUFACTURER":"Google"}'
        stable_url = "https://example.test/v26.1011/Akita_CP3A.261005.005.json"
        beta_url = "https://example.test/v26.1023/Tokay_beta_DP11.261002.005.json"
        canary_url = "https://example.test/v26.1024/Caiman_canary_ZP11.261003.001.json"

        stable_asset = SimpleNamespace(
            name="Akita_CP3A.261005.005.json",
            browser_download_url=stable_url,
            digest="sha256:" + hashlib.sha256(komodo_content).hexdigest(),
            size=len(komodo_content),
            content_type="application/json",
        )
        beta_asset = SimpleNamespace(
            name="Tokay_beta_DP11.261002.005.json",
            browser_download_url=beta_url,
            digest=None,
            size=len(tokay_content),
            content_type="application/json",
        )
        canary_asset = SimpleNamespace(
            name="Caiman_canary_ZP11.261003.001.json",
            browser_download_url=canary_url,
            digest=None,
            size=len(caiman_content),
            content_type="application/json",
        )
        stable_release = SimpleNamespace(
            tag_name="v2026.10.11",
            title="PIF Profiles · 2026.10.11",
            html_url="https://github.com/owner/repo/releases/tag/v2026.10.11",
            published_at=datetime(2026, 10, 11, tzinfo=UTC),
            prerelease=False,
            draft=False,
            get_assets=MagicMock(return_value=[stable_asset]),
        )
        beta_release = SimpleNamespace(
            tag_name="v26.1023",
            title="PIF Profiles · 2026.10.23",
            html_url="https://github.com/owner/repo/releases/tag/v26.1023",
            published_at=datetime(2026, 10, 23, tzinfo=UTC),
            prerelease=False,
            draft=False,
            get_assets=MagicMock(return_value=[beta_asset]),
        )
        canary_release = SimpleNamespace(
            tag_name="v26.1024",
            title="PIF Profiles · 2026.10.24",
            html_url="https://github.com/owner/repo/releases/tag/v26.1024",
            published_at=datetime(2026, 10, 24, tzinfo=UTC),
            prerelease=False,
            draft=False,
            get_assets=MagicMock(return_value=[canary_asset]),
        )
        older_release = SimpleNamespace(
            tag_name="v26.1001",
            title="PIF Profiles · 2026.10.01",
            html_url="https://github.com/owner/repo/releases/tag/v26.1001",
            published_at=datetime(2026, 10, 1, tzinfo=UTC),
            prerelease=False,
            draft=False,
            get_assets=MagicMock(
                side_effect=AssertionError("Older releases should not be queried")
            ),
        )
        manager.client.get_repo.return_value.get_releases.return_value = [
            canary_release,
            beta_release,
            stable_release,
            older_release,
        ]

        responses = {
            stable_url: SimpleNamespace(
                content=komodo_content, raise_for_status=MagicMock()
            ),
            beta_url: SimpleNamespace(
                content=tokay_content, raise_for_status=MagicMock()
            ),
            canary_url: SimpleNamespace(
                content=caiman_content, raise_for_status=MagicMock()
            ),
        }
        mock_get.side_effect = lambda url, **_kwargs: responses[url]

        index = manager.build_release_index(
            target_repo="owner/repo",
            generator_commit="abc1234",
        )

        self.assertEqual(index.generator.repository, "https://github.com/owner/repo")
        self.assertEqual(index.channels["stable"].release.tag, "v2026.10.11")
        self.assertEqual(index.channels["beta"].release.tag, "v26.1023")
        self.assertEqual(index.channels["canary"].release.tag, "v26.1024")
        self.assertEqual(index.channels["stable"].files[0].codename, "komodo")
        self.assertEqual(index.channels["stable"].files[0].channel, "stable")
        self.assertEqual(index.channels["beta"].files[0].device_name, "Pixel 8")
        self.assertEqual(index.channels["beta"].files[0].channel, "beta")
        self.assertEqual(index.channels["canary"].files[0].codename, "caiman")
        self.assertEqual(index.channels["canary"].files[0].channel, "canary")
        older_release.get_assets.assert_not_called()

    def test_write_release_index_is_idempotent(self):
        index = ReleaseIndex(
            generator=GeneratorMetadata(
                name="PIF Config Generator",
                repository="https://github.com/owner/repo",
                version="1.0.0",
            ),
            channels={
                "stable": ChannelReleaseIndex(
                    release=ReleaseMetadata(
                        tag="v26.1023",
                        name="v26.1023",
                        url="https://github.com/owner/repo/releases/tag/v26.1023",
                    ),
                    files=[
                        ReleaseIndexFile(
                            filename="stable_Komodo.json",
                            url="https://example.test/stable_Komodo.json",
                            sha256="a" * 64,
                            size_bytes=2,
                            content_type="application/json",
                        )
                    ],
                )
            },
        )

        with TemporaryDirectory() as tmp_dir:
            output = Path(tmp_dir) / "releases" / "latest.json"
            self.assertTrue(ReleaseManager.write_release_index(index, output))
            self.assertFalse(ReleaseManager.write_release_index(index, output))
            self.assertIn('"schema_version": 2', output.read_text(encoding="utf-8"))



    def test_check_private_repo_uses_private_client_and_api_asset_url(self):
        manager = ReleaseManager(token="pub-token", private_token="priv-token")
        manager.client = MagicMock()
        manager.private_client = MagicMock()

        asset = SimpleNamespace(
            name="caiman_canary.zip",
            url="https://api.github.com/repos/Elcapitanoe/Build-Prop-CANARY/releases/assets/99",
            browser_download_url="https://github.com/Elcapitanoe/Build-Prop-CANARY/releases/download/v1/caiman_canary.zip",
        )
        latest = SimpleNamespace(
            tag_name="v2026.12.17",
            get_assets=MagicMock(return_value=[asset]),
        )
        manager.private_client.get_repo.return_value.get_latest_release.return_value = latest

        with TemporaryDirectory() as tmp_dir:
            results = manager.check_upstream_updates(
                repos=[
                    MonitoredRepo(
                        owner="Elcapitanoe",
                        name="Build-Prop-CANARY",
                        channel="canary",
                        is_private=True,
                    )
                ],
                state_dir=Path(tmp_dir),
            )

        manager.client.get_repo.assert_not_called()
        manager.private_client.get_repo.assert_called_once_with("Elcapitanoe/Build-Prop-CANARY")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["channel"], "canary")
        self.assertEqual(results[0]["assets"][0]["url"], asset.url)

    def test_check_private_repo_skips_without_private_token(self):
        with patch.dict("os.environ", {}, clear=True):
            manager = ReleaseManager(token="pub-token", private_token=None)
            manager.client = MagicMock()

            with TemporaryDirectory() as tmp_dir:
                results = manager.check_upstream_updates(
                    repos=[
                        MonitoredRepo(
                            owner="Elcapitanoe",
                            name="Build-Prop-CANARY",
                            channel="canary",
                            is_private=True,
                        )
                    ],
                    state_dir=Path(tmp_dir),
                )

        self.assertEqual(results, [])
        manager.client.get_repo.assert_not_called()


    def test_build_release_body_groups_channels_and_metadata(self):
        with TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            state_dir = tmp / "state"
            state_dir.mkdir()
            (state_dir / "last_stable_tag.txt").write_text("v2026.10.11\n", encoding="utf-8")
            (state_dir / "last_canary_tag.txt").write_text("v26.1217\n", encoding="utf-8")

            stable_file = tmp / "Komodo_CP3A.261005.005.json"
            stable_file.write_text(
                '{"MODEL":"Pixel 9 Pro XL","DEVICE":"komodo","RELEASE":"17",'
                '"ID":"CP3A.261005.005","SECURITY_PATCH":"2026-10-05"}',
                encoding="utf-8",
            )
            canary_file = tmp / "Akita_canary_ZP11.261016.008.json"
            canary_file.write_text(
                '{"MODEL":"Pixel 8a","DEVICE":"akita","RELEASE":"17",'
                '"ID":"ZP11.261016.008","SECURITY_PATCH":"2026-10-16"}',
                encoding="utf-8",
            )

            body = ReleaseManager.build_release_body(
                release_tag="v26.1217",
                date_str="2026-12-17",
                paths=[canary_file, stable_file],
                state_dir=state_dir,
            )

        self.assertIn("## Unified Release `v26.1217`", body)
        self.assertIn("`stable` (1), `canary` (1)", body)
        self.assertIn("| `stable` | `v2026.10.11` | 1 | `2026-10-05` |", body)
        self.assertIn("| `canary` | `v26.1217` | 1 | `2026-10-16` |", body)
        self.assertIn("### Stable", body)
        self.assertIn("### Canary", body)
        self.assertNotIn("### Beta", body)
        self.assertIn("`Akita_canary_ZP11.261016.008.json`", body)
        self.assertIn("Pixel 9 Pro XL", body)

if __name__ == "__main__":
    unittest.main()

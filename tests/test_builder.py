import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pydantic import ValidationError

from pif_generator.builder import Extractor, ProfileBuilder, PropParser
from pif_generator.cli import parse_assets_json
from pif_generator.models import ChannelType, ExtendedPIFProfile, LegacyPIFProfile
from pif_generator.pipeline import PIFPipeline

SAMPLE_PROP = """
ro.product.manufacturer=Google
ro.product.model=Pixel 9 Pro XL
ro.product.brand=google
ro.product.device=komodo
ro.product.system_ext.name=komodo_beta
ro.system_ext.build.id=CP41.260814.003.B1
ro.system_ext.build.fingerprint=google/komodo_beta/komodo:17/CP41.260814.003.B1/16166531:user/release-keys
ro.system_ext.build.type=user
ro.system_ext.build.tags=release-keys
ro.system_ext.build.version.release=17
ro.product.first_api_level=34
ro.debuggable=0
"""


class TestPIFBuilder(unittest.TestCase):
    def test_parse_assets_json_validates_descriptor_shape(self):
        assets = parse_assets_json(
            '[{"name":"device.zip","url":"https://example.test/device.zip"}]'
        )
        self.assertEqual(
            assets,
            [{"name": "device.zip", "url": "https://example.test/device.zip"}],
        )

        for raw in (
            "{}",
            "[null]",
            '[{"name":"device.zip"}]',
            '[{"name":" ","url":"x"}]',
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_assets_json(raw)

    def test_prop_parser(self):
        props = PropParser.parse(SAMPLE_PROP)
        self.assertEqual(props["ro.product.model"], "Pixel 9 Pro XL")
        self.assertEqual(props["ro.system_ext.build.id"], "CP41.260814.003.B1")
        self.assertEqual(props["ro.product.device"], "komodo")

    def test_build_extended_profile(self):
        props = PropParser.parse(SAMPLE_PROP)
        profile = ProfileBuilder.build_extended(props)
        self.assertIsInstance(profile, ExtendedPIFProfile)
        self.assertEqual(profile.ID, "CP41.260814.003.B1")
        self.assertEqual(profile.BRAND, "google")
        self.assertEqual(profile.DEVICE, "komodo")
        self.assertEqual(profile.MANUFACTURER, "Google")
        self.assertEqual(profile.MODEL, "Pixel 9 Pro XL")
        self.assertEqual(profile.PRODUCT, "komodo_beta")
        self.assertEqual(profile.SECURITY_PATCH, "2026-08-14")
        self.assertEqual(profile.DEVICE_INITIAL_SDK_INT, "34")
        self.assertEqual(profile.TYPE, "user")
        self.assertEqual(profile.TAG, "release-keys")
        self.assertEqual(profile.RELEASE, "17")
        self.assertFalse(profile.DEBUG)
        self.assertEqual(profile.spoofBuild, "1")
        self.assertEqual(profile.spoofProps, "1")
        self.assertEqual(profile.spoofVendingBuild, "1")
        self.assertEqual(profile.model_dump()["spoofProps"], "1")
        self.assertEqual(profile.model_dump()["spoofVendingBuild"], "1")

    def test_build_legacy_profile(self):
        props = PropParser.parse(SAMPLE_PROP)
        profile = ProfileBuilder.build_legacy(props)
        self.assertIsInstance(profile, LegacyPIFProfile)
        self.assertEqual(profile.MODEL, "Pixel 9 Pro XL")
        self.assertEqual(profile.FIRST_API_LEVEL, "34")
        self.assertEqual(profile.SECURITY_PATCH, "2026-08-14")

    def test_product_fallback_order_remains_format_specific(self):
        props = PropParser.parse(SAMPLE_PROP)
        props.pop("ro.product.system_ext.name")
        props["ro.build.product"] = "build-product"
        props["ro.product.name"] = "product-name"

        self.assertEqual(ProfileBuilder.build_legacy(props).PRODUCT, "build-product")
        self.assertEqual(ProfileBuilder.build_extended(props).PRODUCT, "product-name")

    def test_invalid_sdk_validation(self):
        props = PropParser.parse(SAMPLE_PROP)
        props["ro.product.first_api_level"] = "10"
        with self.assertRaises(ValidationError):
            ProfileBuilder.build_extended(props)

    def test_invalid_security_patch_validation(self):
        props = PropParser.parse(SAMPLE_PROP)
        props["ro.build.version.security_patch"] = "2026-13-40"
        with self.assertRaises(ValueError):
            ProfileBuilder.build_extended(props)

    @patch("pif_generator.pipeline.Extractor.from_url", return_value=SAMPLE_PROP)
    def test_zip_profiles_preserve_asset_filename(self, _from_url):
        with TemporaryDirectory() as tmp_dir:
            stable = PIFPipeline(channel=ChannelType.STABLE, output_dir=Path(tmp_dir))
            beta = PIFPipeline(channel=ChannelType.BETA, output_dir=Path(tmp_dir))

            stable_path = stable.process_zip_url(
                "komodo_DP11.261016.003.zip", "https://example.test/komodo.zip"
            )
            beta_path = beta.process_zip_url(
                "komodo_beta_DP11.261016.003.zip", "https://example.test/komodo.zip"
            )

            self.assertEqual(stable_path.name, "komodo_DP11.261016.003.json")
            self.assertEqual(beta_path.name, "komodo_beta_DP11.261016.003.json")
            self.assertNotEqual(stable_path, beta_path)

            untagged_beta = beta.process_zip_url(
                "komodo.zip", "https://example.test/komodo.zip"
            )
            self.assertEqual(untagged_beta.name, "komodo_beta.json")

            canary = PIFPipeline(
                channel=ChannelType.CANARY,
                output_dir=Path(tmp_dir),
                token="secret-canary-token",
            )
            canary_path = canary.process_zip_url(
                "komodo_canary_DP11.261016.003.zip", "https://api.github.com/asset/1"
            )
            self.assertEqual(canary_path.name, "komodo_canary_DP11.261016.003.json")
            untagged_canary = canary.process_zip_url(
                "komodo.zip", "https://api.github.com/asset/2"
            )
            self.assertEqual(untagged_canary.name, "komodo_canary.json")
            retagged_canary = canary.process_zip_url(
                "Akita_beta_ZP11.261016.008.zip", "https://api.github.com/asset/3"
            )
            self.assertEqual(retagged_canary.name, "Akita_canary_ZP11.261016.008.json")
            self.assertEqual(
                _from_url.call_args.kwargs.get("token"), "secret-canary-token"
            )

    @patch("pif_generator.pipeline.Extractor.from_url", return_value=SAMPLE_PROP)
    def test_process_zip_batch_preserves_order(self, _from_url):
        assets = [
            {"name": "akita.zip", "url": "https://example.test/akita.zip"},
            {"name": "komodo.zip", "url": "https://example.test/komodo.zip"},
            {"name": "tokay.zip", "url": "https://example.test/tokay.zip"},
        ]
        with TemporaryDirectory() as tmp_dir:
            pipeline = PIFPipeline(channel=ChannelType.BETA, output_dir=Path(tmp_dir))
            paths = pipeline.process_zip_batch(assets, max_workers=3)

            self.assertEqual(
                [path.name for path in paths],
                ["akita_beta.json", "komodo_beta.json", "tokay_beta.json"],
            )
            for path in paths:
                self.assertTrue(path.is_file())



    @patch("pif_generator.builder.Extractor.from_zip_bytes", return_value=SAMPLE_PROP)
    @patch("pif_generator.builder.requests.get")
    def test_extractor_from_url_adds_auth_headers_for_token(
        self, mock_get, _from_zip_bytes
    ):
        mock_get.return_value.content = b"zip"
        Extractor.from_url("https://api.github.com/repos/o/r/releases/assets/1", token="tok123")
        self.assertEqual(
            mock_get.call_args.kwargs["headers"],
            {
                "Authorization": "Bearer tok123",
                "Accept": "application/octet-stream",
            },
        )

        Extractor.from_url("https://example.test/public.zip")
        self.assertIsNone(mock_get.call_args.kwargs["headers"])

if __name__ == "__main__":
    unittest.main()

import logging
import re
import zipfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter

from .builder import Extractor, ProfileBuilder, PropParser
from .models import ChannelType, ExtendedPIFProfile, LegacyPIFProfile, OutputFormat

logger = logging.getLogger(__name__)

_TOKEN_SPLIT_RE = re.compile(r"[_\-.]+")
_BETA_TOKEN_RE = re.compile(r"(?i)(^|[_\-.])beta(?=[_\-.]|$)")


def channel_from_filename(filename: str) -> str:
    tokens = _TOKEN_SPLIT_RE.split(Path(filename).stem.lower())
    if "canary" in tokens:
        return "canary"
    if "beta" in tokens:
        return "beta"
    return "stable"


def normalize_channel_filename(base_name: str, channel: ChannelType) -> str:
    if channel == ChannelType.BETA and channel_from_filename(base_name) != "beta":
        return f"{base_name}_beta"
    if channel == ChannelType.CANARY:
        if channel_from_filename(base_name) == "canary":
            return base_name
        if _BETA_TOKEN_RE.search(base_name):
            return _BETA_TOKEN_RE.sub(r"\1canary", base_name)
        return f"{base_name}_canary"
    return base_name


class PIFPipeline:
    def __init__(
        self,
        channel: ChannelType = ChannelType.STABLE,
        format_type: OutputFormat = OutputFormat.EXTENDED,
        output_dir: Path = Path("."),
        token: str | None = None,
    ):
        self.channel = channel
        self.format_type = format_type
        self.output_dir = Path(output_dir)
        self.token = token
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def process_prop_content(
        self, prop_content: str
    ) -> ExtendedPIFProfile | LegacyPIFProfile:
        props = PropParser.parse(prop_content)
        if self.format_type == OutputFormat.LEGACY:
            return ProfileBuilder.build_legacy(props)
        return ProfileBuilder.build_extended(props)

    def process_zip_url(
        self,
        asset_name: str,
        url: str,
        session: requests.Session | None = None,
    ) -> Path:
        base_name = normalize_channel_filename(Path(asset_name).stem, self.channel)
        dest_path = self.output_dir / f"{base_name}.json"

        logger.info("Fetching and extracting system.prop from %s", url)
        prop_content = (
            Extractor.from_url(url, session=session, token=self.token)
            if session is not None
            else Extractor.from_url(url, token=self.token)
        )
        profile = self.process_prop_content(prop_content)

        dest_path.write_text(profile.model_dump_json(indent=2), encoding="utf-8")
        logger.info("Generated profile at %s", dest_path)
        return dest_path

    def process_zip_batch(
        self,
        assets: Sequence[dict[str, str]],
        max_workers: int = 8,
    ) -> list[Path]:
        if not assets:
            return []

        workers = min(max_workers, len(assets))
        generated_paths: list[Path] = []
        failures: list[str] = []

        with requests.Session() as session:
            adapter = HTTPAdapter(pool_connections=workers, pool_maxsize=workers)
            session.mount("https://", adapter)
            session.mount("http://", adapter)

            if workers == 1:
                item = assets[0]
                try:
                    generated_paths.append(
                        self.process_zip_url(item["name"], item["url"], session=session)
                    )
                except (
                    OSError,
                    ValueError,
                    zipfile.BadZipFile,
                    requests.RequestException,
                ) as exc:
                    logger.error("Failed processing %s: %s", item["name"], exc)
                    failures.append(f"{item['name']} ({exc})")
            else:
                with ThreadPoolExecutor(max_workers=workers) as executor:
                    futures = [
                        (
                            item["name"],
                            executor.submit(
                                self.process_zip_url,
                                item["name"],
                                item["url"],
                                session,
                            ),
                        )
                        for item in assets
                    ]
                    for name, future in futures:
                        try:
                            generated_paths.append(future.result())
                        except (
                            OSError,
                            ValueError,
                            zipfile.BadZipFile,
                            requests.RequestException,
                        ) as exc:
                            logger.error("Failed processing %s: %s", name, exc)
                            failures.append(f"{name} ({exc})")

        if failures:
            raise RuntimeError(f"Failed to build profile(s): {'; '.join(failures)}")
        return generated_paths

import csv
import logging
import time
from collections.abc import Callable
from typing import Literal, Self

import anyio
import httpx

from tiptoi_dl.images import gme_key

logger = logging.getLogger(__name__)

# OAuth client credentials of the official tiptoi Manager app
CLIENT_ID = "tiptoi-manager-v2"
CLIENT_SECRET = "CYmWkYyhY3traWuGd5cHcNV"
TOKEN_URL = "https://oauth.ravensburger.com/oauth/token"

languages = Literal["de_DE", "nl_NL", "fr_FR", "it_IT", "ru_RU"]

# Public list of all audio files (id, version, url, fileName), no auth needed
CSV_URL = "https://cdn.ravensburger.de/db/tiptoi.csv"

# Scraped catalog used by the old CLI, includes cover image URLs per .gme file
PRODUCT_IMAGES_URL = "https://bouni.github.io/tiptoi-dl/products.json"


def parse_csv_catalog(data: bytes) -> list[dict]:
    """Parse tiptoi.csv into product dicts shaped like the API's "products"."""
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    lines = text.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.lower().startswith("items._id")),
        None,
    )
    if start is None:
        return []
    products = []
    for row in csv.reader(lines[start + 1 :]):
        if len(row) < 3:
            continue
        item_id, version, url = (cell.strip() for cell in row[:3])
        if not url.lower().split("?")[0].endswith(".gme"):
            continue  # firmware and WLAN module updates
        file_name = url.split("?")[0].rsplit("/", 1)[-1]
        name = row[3].strip() if len(row) > 3 and row[3].strip() else file_name[:-4]
        products.append(
            {
                "id": item_id,
                "name": name.replace("_", " "),
                "categories": [],
                "description": "",
                "gameFiles": [
                    {"url": url, "fileName": file_name, "version": version}
                ],
            }
        )
    return products


class TipToiAPI:
    def __init__(self, jwt: str | None = None):
        self.jwt = jwt
        self.jwt_expires_at = float("inf") if jwt else 0.0
        self.base_url = "https://ttapiv2.ravensburger.com/api/v2"
        self.client = httpx.AsyncClient(
            headers={
                "Host": "ttapiv2.ravensburger.com",
                "Accept": "*/*",
                "User-Agent": "tiptoiManager/5.2",
                "X-Unity-Version": "2021.3.30f1",
            }
        )
        if jwt:
            self.client.headers["Authorization"] = f"Bearer {jwt}"
        self.file_client = httpx.AsyncClient(
            headers={
                "Accept": "*/*",
                "User-Agent": "tiptoiManager/5.2",
            }
        )

    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self.client.aclose()
        await self.file_client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.aclose()

    async def _ensure_token(self) -> None:
        """Fetch a new bearer token if there is none or it is about to expire."""
        if time.monotonic() < self.jwt_expires_at:
            return
        r = await self.client.post(
            TOKEN_URL,
            headers={"Host": "oauth.ravensburger.com"},
            auth=(CLIENT_ID, CLIENT_SECRET),
            data={"grant_type": "client_credentials"},
        )
        r.raise_for_status()
        token = r.json()
        self.jwt = token["access_token"]
        # Refresh a minute early to avoid using a token right as it expires
        self.jwt_expires_at = time.monotonic() + token.get("expires_in", 0) - 60
        self.client.headers["Authorization"] = f"Bearer {self.jwt}"

    async def get_catalog(self, language: languages = "de_DE") -> dict:
        catalog: dict = {}
        try:
            await self._ensure_token()
            r = await self.client.get(f"{self.base_url}/catalog/{language}")
            if r.is_success:
                catalog = r.json()
            else:
                logger.error("Failed to fetch catalog: %s", r.status_code)
        except httpx.HTTPError as exc:
            logger.error("Failed to fetch catalog: %s", exc)
        if catalog.get("products"):
            return catalog
        # The app API has been returning an empty catalog since late 2026.
        # Fall back to Ravensburger's public CSV list (German books only).
        logger.info("API catalog empty, falling back to %s", CSV_URL)
        try:
            return {"products": await self.get_csv_catalog()}
        except httpx.HTTPError as exc:
            logger.error("Failed to fetch CSV catalog: %s", exc)
            return catalog

    async def get_csv_catalog(self) -> list[dict]:
        """Fetch the public CSV list and turn it into API-style product dicts."""
        r = await self.file_client.get(CSV_URL, timeout=30)
        r.raise_for_status()
        return parse_csv_catalog(r.content)

    async def get_product_image_map(self) -> dict[str, str]:
        """Map normalised .gme file names to cover image URLs."""
        r = await self.file_client.get(PRODUCT_IMAGES_URL, timeout=30)
        r.raise_for_status()
        return {
            gme_key(entry["gme"]): entry["img"]
            for entry in r.json()
            if entry.get("gme") and entry.get("img")
        }

    async def get_image_bytes(self, url: str) -> bytes:
        """Download an image and return its raw bytes."""
        r = await self.file_client.get(url, timeout=30)
        r.raise_for_status()
        return r.content

    async def get_audiofile(
        self,
        url: str,
        filename: str,
        on_progress: Callable[[int, int], None] | None = None,
    ):
        async with self.file_client.stream("GET", url) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length", 0))
            downloaded = 0
            async with await anyio.open_file(filename, "wb") as f:
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    await f.write(chunk)
                    downloaded += len(chunk)
                    if on_progress:
                        on_progress(downloaded, total)

    # async def get_firmware_updates(self, language: languages = "de_DE") -> dict:
    #     r = await self.file_client.get(f"{self.base_url}/config/{language}/WIN")
    #     if r.is_success:
    #         return r.json()
    #     logging.error("Failed to fetch firmware info: %s", r.status_code)
    #     return {}


def main():
    import asyncio

    async def run() -> None:
        async with TipToiAPI() as api:
            catalog = await api.get_catalog()
            print(f"Catalog entries: {len(catalog)}")
            if itemdata := catalog.get("products", []):
                print(len(itemdata))
                itemdata = itemdata[int(len(itemdata) / 2)]
                print(itemdata)
                await api.get_audiofile(
                    itemdata.get("gameFiles", {})[0].get("url"),
                    itemdata.get("gameFiles", {})[0].get("fileName"),
                )

    asyncio.run(run())


if __name__ == "__main__":
    main()

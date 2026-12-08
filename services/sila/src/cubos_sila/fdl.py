"""Export the Feature Definition Language files this server serves."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from sila.client import Client, ClientConfig

from .config import Settings
from .connector import CubOSConnector


EXPORT_UUID = "00000000-0000-4000-8000-000000000000"


def filename(identifier: str) -> str:
    # ai.ursalabs/cubos.appliance/RunData/v1 -> RunData-v1.sila.xml
    parts = identifier.split("/")
    return f"{parts[-2]}-{parts[-1]}.sila.xml"


async def definitions() -> dict[str, str]:
    """Start an isolated server on an ephemeral loopback port and read every CubOS feature definition."""
    settings = Settings(server_uuid=EXPORT_UUID, port=0, fault_injection=True, api_url="http://127.0.0.1:9")
    connector = CubOSConnector(settings)
    await connector.start()
    try:
        port = int(connector.sila_server._address.rsplit(":", 1)[1])
        async with Client(ClientConfig("127.0.0.1", port, tls=False, default_timeout=5000)) as client:
            return {
                identifier: await client.get_feature_definition(identifier)
                for identifier in sorted(await client.get_implemented_features())
                if identifier.startswith("ai.ursalabs/")
            }
    finally:
        await connector.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the CubOS SiLA Feature Definition Language files")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args(argv)
    args.directory.mkdir(parents=True, exist_ok=True)
    for identifier, content in asyncio.run(definitions()).items():
        (args.directory / filename(identifier)).write_text(content.rstrip() + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Authenticate and identify a Blender session for the launcher."""

import asyncio
import json
import sys

from herethere.everywhere.config import ConnectionConfig
from herethere.there.client import Client


async def inspect_session(config, wheel_digest):
    client = Client()
    try:
        try:
            await client.connect(config)
        except ConnectionRefusedError:
            return None
        identity = await client.get(
            "[__name__, globals().get('server_build'), list(bpy.app.version)]"
        )
        name, remote_build, blender_version = identity
        if name != "__herethere_blender__":
            raise ValueError("Expected a managed Blender session")
        if wheel_digest is not None and wheel_digest != remote_build:
            raise ValueError("Running Blender session uses a different wheel")
        if (
            not isinstance(blender_version, list)
            or len(blender_version) != 3  # major, minor, patch  # noqa: PLR2004
            or not all(type(n) is int for n in blender_version)
        ):
            raise ValueError("Invalid Blender version")
        return blender_version
    finally:
        await client.disconnect()


if __name__ == "__main__":
    config_path, wheel_digest = sys.argv[1:]
    try:
        config = ConnectionConfig.load("there", config_path)
        result = asyncio.run(inspect_session(config, wheel_digest or None))
    except Exception as exc:
        sys.exit(str(exc) or type(exc).__name__)
    print(json.dumps(result))

"""Serve foreground requests from Blender's persistent main-thread timer."""

import asyncio

import bpy

from herethere.here import ServerConfig, start_server


def start(config_path, build):
    loop = asyncio.new_event_loop()
    namespace = {"__name__": "__herethere_blender__", "bpy": bpy, "server_build": build}
    server = loop.run_until_complete(
        start_server(ServerConfig.load(prefix="here", path=config_path), namespace)
    )

    def tick():
        loop.call_soon(loop.stop)
        loop.run_forever()
        return 0.02

    # Keep the running server alive with its timer across .blend file loads.
    tick.server = server
    bpy.app.timers.register(tick, persistent=True)

"""Relay two fixed lab ports, preserving TCP half-closes."""
import asyncio
import os
from contextlib import AsyncExitStack
from functools import partial


async def copy(reader, writer):
    while chunk := await reader.read(65536):
        writer.write(chunk)
        await writer.drain()
    writer.write_eof()


async def forward(host, port, reader, writer):
    try:
        upstream, remote = await asyncio.open_connection(host, port)
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(copy(reader, remote))
                group.create_task(copy(upstream, writer))
        finally:
            remote.close()
    finally:
        writer.close()


def routes(mode):
    # The optional relay represents a scripted lab identity, not the client address.
    if mode == "relay":
        return [("sensor", 2222, 2222)]
    listeners = [("sensor", 2222, 2222), ("dashboard", 8080, 8080)]
    if mode == "two-listeners":
        listeners.append(("lab-relay", 2222, 2223))
    return listeners


async def main():
    async with AsyncExitStack() as stack:
        for host, port, listener in routes(os.getenv('EDGE_LAB_MODE')):
            await stack.enter_async_context(await asyncio.start_server(partial(forward, host, port), '0.0.0.0', listener))
        await asyncio.Event().wait()


if __name__ == '__main__':
    asyncio.run(main())

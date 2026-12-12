"""Relay two fixed lab ports, preserving TCP half-closes."""
import asyncio
import os
from contextlib import AsyncExitStack
from functools import partial


class Relay:
    """Share one admission limit across listeners and one idle timer per socket pair."""

    def __init__(self, capacity=64, idle_seconds=120):
        self.capacity = capacity
        self.idle_seconds = idle_seconds
        self.active = 0

    async def copy(self, reader, writer, timer):
        while chunk := await reader.read(65536):
            timer.reschedule(asyncio.get_running_loop().time() + self.idle_seconds)
            writer.write(chunk)
            await writer.drain()
        writer.write_eof()

    async def forward(self, host, port, reader, writer):
        if self.active >= self.capacity:
            writer.close()
            return
        self.active += 1
        remote = None
        try:
            async with asyncio.timeout(self.idle_seconds) as timer:
                upstream, remote = await asyncio.open_connection(host, port)
                async with asyncio.TaskGroup() as group:
                    group.create_task(self.copy(reader, remote, timer))
                    group.create_task(self.copy(upstream, writer, timer))
        except* OSError:
            # A timeout or disconnected peer ends only its own relay.
            pass
        finally:
            if remote is not None:
                remote.close()
            writer.close()
            self.active -= 1


def routes(mode):
    # The optional relay represents a scripted lab identity, not the client address.
    if mode == "relay":
        return [("sensor", 2222, 2222)]
    listeners = [("sensor", 2222, 2222), ("dashboard", 8080, 8080)]
    if mode == "two-listeners":
        listeners.append(("lab-relay", 2222, 2223))
    return listeners


async def main():
    relay = Relay()
    async with AsyncExitStack() as stack:
        for host, port, listener in routes(os.getenv('EDGE_LAB_MODE')):
            await stack.enter_async_context(await asyncio.start_server(partial(relay.forward, host, port), '0.0.0.0', listener))
        await asyncio.Event().wait()


if __name__ == '__main__':
    asyncio.run(main())

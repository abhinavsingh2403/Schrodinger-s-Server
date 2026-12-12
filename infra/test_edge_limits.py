"""Check loopback relay admission, idle cleanup and TCP half-closes."""
import asyncio
from functools import partial

from infra.edge_forward import Relay


def test_idle_burst_and_slow_peer():
    asyncio.run(asyncio.wait_for(exercise_relay(), timeout=15))


async def exercise_relay():
    admitted = 0

    async def echo(reader, writer):
        nonlocal admitted
        admitted += 1
        try:
            while chunk := await reader.read(128):
                writer.write(chunk)
                await writer.drain()
        finally:
            writer.close()

    host = "127.0.0.1"
    relay = Relay(capacity=16, idle_seconds=.4)
    async with await asyncio.start_server(echo, host, 0) as upstream:
        callback = partial(relay.forward, host, upstream.sockets[0].getsockname()[1])
        async with await asyncio.start_server(callback, host, 0, backlog=256) as edge:
            port = edge.sockets[0].getsockname()[1]
            clients = await asyncio.gather(*(asyncio.open_connection(host, port) for _ in range(200)))
            sender = None
            try:
                for reader, _ in clients:
                    try:
                        assert await reader.read(1) == b""
                    except ConnectionResetError:
                        pass
                assert 0 < admitted < len(clients)
                slow, sender = await asyncio.open_connection(host, port)
                for _ in range(6):
                    sender.write(b"x")
                    assert await slow.readexactly(1) == b"x"
                    await asyncio.sleep(.1)
                assert relay.active == 1
                reader, writer = await asyncio.open_connection(host, port)
                writer.write(b"ready")
                writer.write_eof()
                assert await reader.read() == b"ready"
                writer.close()
                assert await slow.read() == b""
                assert relay.active == 0
            finally:
                if sender:
                    sender.close()
                for _, writer in clients:
                    writer.close()

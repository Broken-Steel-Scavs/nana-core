# -*- coding: utf-8 -*-
r"""Protocol-agnostic TCP relay — expose a loopback service on another interface.

Listens on (bind_host, bind_port) and splices every connection to
(target_host, target_port). HTTP, SSE and WebSocket all pass through untouched.

Use case: a service bound to 127.0.0.1 needs to be reachable on a tunnel/VPN
interface without rebinding the service itself.

Pure stdlib asyncio. No side effects on import.
"""
import asyncio

BUF = 64 * 1024


async def _pipe(reader, writer):
    try:
        while True:
            data = await reader.read(BUF)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    except Exception:
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


class Relay:
    def __init__(self, bind_host, bind_port, target_host="127.0.0.1", target_port=None):
        self.bind_host = bind_host
        self.bind_port = bind_port
        self.target_host = target_host
        self.target_port = target_port if target_port is not None else bind_port
        self._server = None

    async def _handle(self, cr, cw):
        try:
            ur, uw = await asyncio.open_connection(self.target_host, self.target_port)
        except OSError:
            try:
                cw.close()
            except Exception:
                pass
            return
        await asyncio.gather(_pipe(cr, uw), _pipe(ur, cw))

    async def start(self):
        self._server = await asyncio.start_server(
            self._handle, self.bind_host, self.bind_port, reuse_address=True)
        return self._server

    async def serve_forever(self):
        if not self._server:
            await self.start()
        async with self._server:
            await self._server.serve_forever()

    def close(self):
        if self._server:
            self._server.close()


def relay_command(bind_host, bind_port, target_port=None):
    """Return the CLI command string to run this relay as a standalone process."""
    tp = target_port if target_port is not None else bind_port
    return "python -m mods.world-tools-cloud.web %s %d %d" % (bind_host, bind_port, tp)


if __name__ == "__main__":
    import sys
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8080
    target = int(sys.argv[3]) if len(sys.argv) > 3 else port
    relay = Relay(host, port, "127.0.0.1", target)
    print("[relay] %s:%d -> 127.0.0.1:%d" % (host, port, target), flush=True)
    try:
        asyncio.run(relay.serve_forever())
    except KeyboardInterrupt:
        pass

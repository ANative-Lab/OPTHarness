"""Run the Claude CLI with a container-local relay to its session model bridge."""

import asyncio
import os
from pathlib import Path
import sys


async def relay(client_reader, client_writer):
    async def forward(reader, writer):
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        writer.write_eof()

    upstream_writer = None
    transfers = []
    try:
        socket_path = Path(__file__).with_name("model.sock")
        upstream_reader, upstream_writer = await asyncio.open_unix_connection(socket_path)
        transfers = [
            asyncio.create_task(forward(client_reader, upstream_writer)),
            asyncio.create_task(forward(upstream_reader, client_writer)),
        ]
        await asyncio.gather(*transfers)
    except OSError:
        pass
    finally:
        for transfer in transfers:
            transfer.cancel()
        await asyncio.gather(*transfers, return_exceptions=True)
        client_writer.close()
        if upstream_writer is not None:
            upstream_writer.close()


async def main():
    async with await asyncio.start_server(relay, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        env = {
            **os.environ,
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
            "CLAUDE_CONFIG_DIR": "/tmp/optharness-claude-config",
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }
        process = await asyncio.create_subprocess_exec(
            "/opt/optharness-claude-bin", *sys.argv[1:], env=env,
        )
        return await process.wait()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

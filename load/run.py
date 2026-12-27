"""Isolated loopback server and real dispatch worker processes."""

import asyncio
import os
import socket
import subprocess
import sys
from contextlib import contextmanager
from tempfile import TemporaryFile

import httpx
import uvicorn

from load.api import DispatchClient
from load.audit import audit
from load.driver import drive
from load.recovery import recover


@contextmanager
def process(module, *args, pass_fds=()):
    with TemporaryFile() as logs:
        child = subprocess.Popen(
            [sys.executable, "-m", module, *args],
            pass_fds=pass_fds,
            stdout=logs,
            stderr=subprocess.STDOUT,
        )
        try:
            yield child
            if child.poll() is not None:
                raise RuntimeError(f"{module} exited unexpectedly")
        except Exception:
            logs.seek(max(0, logs.tell() - 1500))
            print(logs.read().decode(errors="replace"))
            raise
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def worker():
    return process("backend.dispatch.worker")


async def main(mode):
    if not os.environ.get("COMPOSE_PROJECT_NAME", "").startswith("tomato-load-"):
        raise RuntimeError("Use the Make targets with a disposable database")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        fd = sock.fileno()
        with process(
            "load.run",
            "serve",
            str(fd),
            pass_fds=(fd,),
        ):
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10
            ) as http:
                async with asyncio.timeout(15):
                    while True:
                        try:
                            (await http.get("/")).raise_for_status()
                            break
                        except httpx.ConnectError:
                            await asyncio.sleep(0.1)
                api = DispatchClient(http, os.environ["TOMATO_WEBHOOK_SECRET"])
                if mode == "recovery-test":
                    ready = await recover(api, worker)
                else:
                    with worker(), worker():
                        ready = await drive(api, smoke=mode == "load-smoke")
                await audit(ready)


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        config = uvicorn.Config("backend.main:app", access_log=False)
        uvicorn.Server(config).run(sockets=[socket.socket(fileno=int(sys.argv[2]))])
    else:
        asyncio.run(main(sys.argv[1]))

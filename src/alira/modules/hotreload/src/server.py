"""One authenticated loopback control service per Alira deployment."""

import asyncio
import errno
import json
import os
import secrets
from collections.abc import Coroutine
from dataclasses import fields
from random import sample

from alira.kernel import DependencyError
from alira.shared import logger
from alira.shared.application import config

from .shared.control import (
    ADDRESS,
    MAX_MESSAGE,
    PROTOCOL,
    SERVICE,
    acquire_primary,
    deployment_id,
    encode,
    proof,
    read_message,
    verified,
)
from .shared.events import HotreloadRequest, HotreloadResult, _change


class ControlServer:
    """Own the listener, peer tasks, and the deployment's independent primary lock."""

    def __init__(self):
        directory = config.deployment_state_directory()
        self._lock = None
        self._key_path = directory / "hotreload.key"
        self._key = secrets.token_bytes(32)
        self._instance = secrets.token_hex(16)
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task] = set()

    @property
    def serving(self) -> bool:
        return self._server is not None and self._server.is_serving()

    async def start(self, targets: tuple[str, ...]) -> str:
        """Try each registered port at most once in random order under the primary lock."""
        self._lock, registry = acquire_primary()
        for port in sample(registry, k=len(registry)):
            try:
                self._server = await asyncio.start_server(
                    self._accept, ADDRESS, port, limit=MAX_MESSAGE, start_serving=False,
                )
                break
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE:
                    raise
        else:
            raise DependencyError("No available port in HOTRELOAD.ports")

        # Replace any key left by a crashed owner before accepting connections.
        self._key_path.unlink(missing_ok=True)
        descriptor = os.open(self._key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "wb") as key:
            key.write(self._key)
        await self._server.start_serving()
        if targets:
            # Startup holds the manager transaction. Submit without waiting for it.
            self._track(self._initial(HotreloadRequest("reload", targets)))
        return f"hotreload listening on {ADDRESS}:{port} (pid {os.getpid()})"

    def _track(self, coroutine: Coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if not self.serving or len(self._tasks) >= 64:
            writer.close()
            return
        task = self._track(self._serve(reader, writer))
        # Also close connections cancelled before the coroutine starts.
        task.add_done_callback(lambda _: writer.close())

    async def _initial(self, request: HotreloadRequest) -> None:
        result = await self._execute(request)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)

    async def _execute(self, request: HotreloadRequest) -> dict:
        try:
            result = await _change(request)
        except Exception as exc:  # noqa: BLE001 - report entry and hook failures to this client
            logger.exception("Hotreload request failed")
            return {"instance": self._instance, "error": f"{type(exc).__name__}: {exc}"[:3000]}
        return {
            "pid": os.getpid(), "instance": self._instance,
            **{field.name: sorted(getattr(result, field.name)) for field in fields(HotreloadResult)},
        }

    async def _authenticate(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
    ) -> HotreloadRequest | None:
        """A probe grants one challenge on this connection and no runtime access."""
        probe = await read_message(reader)
        nonce = probe.get("nonce")
        if probe.get("action") != "probe" or not isinstance(nonce, str):
            return None
        challenge = secrets.token_hex(32)
        identity = {
            "service": SERVICE, "protocol": PROTOCOL, "deployment": deployment_id(),
            "instance": self._instance, "pid": os.getpid(), "challenge": challenge,
        }
        identity["proof"] = proof(self._key, "server", nonce, identity)
        writer.write(encode(identity))
        await writer.drain()
        command = await read_message(reader)
        action, names = command.get("action"), command.get("names")
        if not isinstance(names, list) or not verified(
            command.get("proof"), proof(self._key, "client", challenge, action, names),
        ):
            return None
        return HotreloadRequest(action, tuple(names))

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(5):
                request = await self._authenticate(reader, writer)
        except (OSError, TypeError, ValueError, RecursionError):
            # Reject malformed, idle or disconnected peers before event dispatch.
            return
        except DependencyError as exc:
            reply = {"instance": self._instance, "error": str(exc)[:3000]}
        else:
            if request is None:
                return
            reply = await self._execute(request)

        try:
            writer.write(encode(reply))
            await writer.drain()
        except ConnectionError:
            pass  # A disconnected observer does not undo an admitted change.
        except ValueError as exc:
            logger.warning(f"Could not encode hotreload result: {exc}")

    async def stop(self) -> None:
        """Close peer connections before releasing the bound port and ownership."""
        try:
            if self._server is not None:
                self._server.close()
            for task in self._tasks:
                task.cancel()
            if self._tasks:
                await asyncio.gather(*self._tasks, return_exceptions=True)
            if self._server is not None:
                await self._server.wait_closed()
        finally:
            if self._lock is not None:
                try:
                    self._key_path.unlink(missing_ok=True)
                finally:
                    self._lock.release()
                    self._lock = None

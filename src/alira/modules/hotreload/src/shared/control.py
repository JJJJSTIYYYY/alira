"""Loopback discovery and client commands for the current Alira deployment."""

import asyncio
import hashlib
import hmac
import json
import os
import secrets
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager, closing
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from filelock import FileLock, Timeout

from alira.kernel import DependencyError
from alira.shared.application import config
from alira.utils.config import YamlConfig

from .events import HotreloadRequest

ADDRESS = "127.0.0.1"
SERVICE = "alira.hotreload"
PROTOCOL = 1
PROBE_TIMEOUT = 0.5
COMMAND_TIMEOUT = 120
MAX_MESSAGE = 64 * 1024


@dataclass(slots=True)
class _Reservation:
    """Transfer the CLI's election lock and probed registry to startup exactly once."""

    lock: FileLock | None
    registry: tuple[int, ...]


_reservation: ContextVar[_Reservation | None] = ContextVar("hotreload.reservation", default=None)


def ports() -> tuple[int, ...]:
    """Read the deployment's distinct candidate ports."""
    settings = YamlConfig(
        config.deployment_state_directory() / "config.yaml",
        defaults=Path(config.ALIRA_HOME) / "config.yaml",
    )
    values = settings.get("HOTRELOAD.ports", list(range(17460, 17470)))
    if (
        not isinstance(values, list) or not values or len(values) > 32
        or any(type(port) is not int or not 1 <= port <= 65535 for port in values)
    ):
        raise DependencyError("HOTRELOAD.ports must list 1 to 32 TCP ports (1-65535)")
    return tuple(dict.fromkeys(values))


def deployment_id() -> str:
    """Separate installations and users without advertising local paths."""
    return hashlib.sha256(os.fsencode(config.deployment_state_directory())).hexdigest()


def _primary_lock() -> FileLock:
    """Use a different lock from the deployment transaction, scoped to one installation."""
    directory = config.deployment_state_directory()
    directory.mkdir(parents=True, exist_ok=True)
    return FileLock(directory / "hotreload.lock", timeout=0)


def acquire_primary() -> tuple[FileLock, tuple[int, ...]]:
    """Claim a CLI reservation or elect a primary for an embedded application."""
    reservation = _reservation.get()
    if reservation is not None and reservation.lock is not None:
        lock, reservation.lock = reservation.lock, None
        return lock, reservation.registry
    registry = ports()
    lock = _primary_lock()
    try:
        lock.acquire()
    except Timeout as exc:
        raise DependencyError("A hotreload primary already owns this deployment") from exc
    return lock, registry


def request_for(names: Sequence[str], options: Mapping[str, str | bool]) -> HotreloadRequest:
    """Interpret a module argument group without reserving module names."""
    if not options:
        return HotreloadRequest("reload" if names else "status", tuple(names))
    if options == {"status": True} and not names:
        return HotreloadRequest("status", ())
    if options.keys() == {"unload"}:
        # The run parser consumes the first name after --unload as its value.
        first = options["unload"]
        targets = (first, *names) if isinstance(first, str) else tuple(names)
        if targets and all(targets):
            return HotreloadRequest("unload", targets)
    raise DependencyError(
        "Use 'hotreload NAME ...', 'hotreload NAME ... --unload' or 'hotreload --status'"
    )


def encode(message: dict) -> bytes:
    """One bounded JSON object per line."""
    line = json.dumps(message, separators=(",", ":")).encode() + b"\n"
    if len(line) > MAX_MESSAGE:
        raise ValueError("Hotreload message too large")
    return line


async def read_message(reader: asyncio.StreamReader) -> dict:
    line = await reader.readline()
    if not line.endswith(b"\n") or len(line) > MAX_MESSAGE:
        raise ValueError("Incomplete hotreload message")
    message = json.loads(line)
    if not isinstance(message, dict):
        raise TypeError("Expected a hotreload message")
    return message


def proof(key: bytes, *parts: object) -> str:
    """Bind the authentication tag to a role, a fresh challenge and the payload."""
    payload = json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()
    return hmac.digest(key, payload, "sha256").hex()


def verified(signature: object, expected: str) -> bool:
    return isinstance(signature, str) and hmac.compare_digest(signature.encode(), expected.encode())


type _Connection = tuple[asyncio.StreamReader, asyncio.StreamWriter, dict, bytes]


async def _probe(port: int, writers: set[asyncio.StreamWriter]) -> _Connection | None:
    try:
        async with asyncio.timeout(PROBE_TIMEOUT):
            reader, writer = await asyncio.open_connection(ADDRESS, port, limit=MAX_MESSAGE)
    except (ConnectionRefusedError, TimeoutError):
        return None
    writers.add(writer)
    nonce = secrets.token_hex(32)
    try:
        async with asyncio.timeout(PROBE_TIMEOUT):
            writer.write(encode({"action": "probe", "nonce": nonce}))
            await writer.drain()
            identity = await read_message(reader)
    except (OSError, TypeError, ValueError, RecursionError):
        return None
    if identity.get("service") != SERVICE or identity.get("deployment") != deployment_id():
        return None
    if identity.get("protocol") != PROTOCOL:
        raise DependencyError("Incompatible hotreload protocol. Restart the primary process.")
    key = (config.deployment_state_directory() / "hotreload.key").read_bytes()
    signature = identity.pop("proof", None)
    if not verified(signature, proof(key, "server", nonce, identity)):
        raise DependencyError("Cannot authenticate the hotreload service")
    return reader, writer, identity, key


async def _send(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, peer: dict, key: bytes,
    request: HotreloadRequest,
) -> None:
    """Never send again if the server could already have admitted this request."""
    try:
        signature = proof(key, "client", peer["challenge"], request.action, request.names)
        command = encode({"action": request.action, "names": request.names, "proof": signature})
    except ValueError as exc:
        raise DependencyError(str(exc)) from exc
    try:
        async with asyncio.timeout(COMMAND_TIMEOUT):
            writer.write(command)
            await writer.drain()
            response = await read_message(reader)
        if response.get("instance") != peer["instance"]:
            raise ValueError("Unexpected hotreload instance")
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        raise DependencyError(
            "Hotreload result unknown. Check 'hotreload --status' before retrying."
        ) from exc
    if "error" in response:
        raise DependencyError(response["error"])
    print(json.dumps(response, ensure_ascii=False, sort_keys=True))
    if response["failed"]:
        raise DependencyError("Failed to start: " + ", ".join(response["failed"]))


async def _discover(
    registry: tuple[int, ...], writers: set[asyncio.StreamWriter],
) -> _Connection | None:
    """Race probes without letting a faulty peer preempt a valid primary."""
    probes = [asyncio.create_task(_probe(port, writers)) for port in registry]
    error = None
    try:
        for completed in asyncio.as_completed(probes):
            try:
                peer = await completed
            except (DependencyError, OSError) as exc:
                error = exc
                continue
            if peer is not None:
                return peer
        if error is not None:
            raise error
        return None
    finally:
        for task in probes:
            task.cancel()
        await asyncio.gather(*probes, return_exceptions=True)


async def _forward(request: HotreloadRequest, registry: tuple[int, ...]) -> bool:
    """Keep just the authenticated connection and submit the command once."""
    writers: set[asyncio.StreamWriter] = set()
    try:
        peer = await _discover(registry, writers)
        if peer is None:
            return False
        reader, writer, identity, key = peer
        writers.remove(writer)
    finally:
        for other in writers:
            other.close()

    with closing(writer):
        await _send(reader, writer, identity, key, request)
    return True


@asynccontextmanager
async def control_launch(
    names: Sequence[str], options: Mapping[str, str | bool],
) -> AsyncIterator[bool]:
    """Yield whether the CLI should boot the kernel or has already forwarded the call.

    Probe all ports concurrently. A concurrent cold start may own the process lock
    before its listener is ready. Give that process time to start without
    running another local deployment preflight.
    """
    request = request_for(names, options)
    registry = ports()
    if await _forward(request, registry):
        yield False
        return
    if options:
        raise DependencyError("No running hotreload service for this deployment")

    lock = _primary_lock()
    try:
        lock.acquire()
    except Timeout as exc:
        deadline = asyncio.get_running_loop().time() + 3
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.1)
            if await _forward(request, registry):
                yield False
                return
        raise DependencyError(
            "Hotreload is running but did not respond. Check HOTRELOAD.ports and retry."
        ) from exc

    reservation = _Reservation(lock, registry)
    token = _reservation.set(reservation)
    try:
        yield True
    finally:
        _reservation.reset(token)
        # A failed preflight never reached module startup. Once claimed, the
        # listener owns the lock until shutdown, even if the CLI exits earlier.
        if reservation.lock is not None:
            reservation.lock.release()

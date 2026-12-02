"""RCON-клиент (протокол Source RCON) для вызова remote-интерфейса мода factorio_ai.

Пакет: int32 size | int32 id | int32 type | body (UTF-8) | 0x00 | 0x00, little-endian,
size = 10 + len(body). Типы: 3 — авторизация, 2 — команда / ответ на авторизацию, 0 — ответ на команду.
Неудачная авторизация: сервер отвечает пакетом с id = -1.

Команды мода идут как `/silent-command remote.call("factorio_ai", ...)`: тихо (без записи в чат
от имени консоли), а результат вызова возвращается клиенту через rcon.print.
"""

from __future__ import annotations

import itertools
import json
import socket
import struct
from typing import Any, Callable

SERVERDATA_RESPONSE_VALUE = 0
SERVERDATA_EXECCOMMAND = 2
SERVERDATA_AUTH_RESPONSE = 2
SERVERDATA_AUTH = 3

MAX_BODY = 4096 - 10  # лимит Source RCON на запрос; Factorio принимает и больше, но держим протокольный
INTERFACE = "factorio_ai"

SocketFactory = Callable[[tuple[str, int], float], socket.socket]


class RconError(Exception):
    """Ошибка соединения или протокола RCON."""


class RconAuthError(RconError):
    """Неверный пароль RCON."""


def encode_packet(packet_id: int, packet_type: int, body: str) -> bytes:
    payload = body.encode("utf-8")
    if len(payload) > MAX_BODY:
        raise RconError(f"тіло RCON-пакета завелике: {len(payload)} байт (ліміт {MAX_BODY})")
    size = 10 + len(payload)
    return struct.pack("<iii", size, packet_id, packet_type) + payload + b"\x00\x00"


def lua_string(text: str) -> str:
    """Строка как литерал Lua в двойных кавычках (экранируются \\, \", переводы строк и NUL)."""
    out = ['"']
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\x00":
            out.append("\\0")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def remote_call_command(function: str, *args: Any) -> str:
    """Текст консольной команды для remote.call("factorio_ai", function, ...) с выводом результата."""
    lua_args = ", ".join(lua_string(a) if isinstance(a, str) else json.dumps(a) for a in args)
    call = f"remote.call({lua_string(INTERFACE)}, {lua_string(function)}"
    if lua_args:
        call += f", {lua_args}"
    call += ")"
    return f"/silent-command rcon.print({call})"


def command_fits(command: str) -> bool:
    """Поместится ли команда в один RCON-пакет."""
    return len(command.encode("utf-8")) <= MAX_BODY


def _default_factory(address: tuple[str, int], timeout: float) -> socket.socket:
    return socket.create_connection(address, timeout=timeout)


class RconClient:
    """Клиент RCON. Использование: `with RconClient(host, port, password) as rcon: rcon.reply("...")`."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 27015,
        password: str = "",
        timeout: float = 5.0,
        socket_factory: SocketFactory | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self._password = password
        self.timeout = timeout
        self._factory = socket_factory or _default_factory
        self._sock: socket.socket | None = None
        self._ids = itertools.count(1)

    # --- соединение ---------------------------------------------------------------------------

    def connect(self) -> None:
        if self._sock is not None:
            return
        try:
            sock = self._factory((self.host, self.port), self.timeout)
        except OSError as exc:
            raise RconError(f"не вдалося підключитися до RCON {self.host}:{self.port}: {exc}") from exc
        self._sock = sock
        try:
            self._authenticate()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def __enter__(self) -> "RconClient":
        self.connect()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def connected(self) -> bool:
        return self._sock is not None

    # --- низкий уровень -------------------------------------------------------------------------

    def _recv_exact(self, count: int) -> bytes:
        assert self._sock is not None
        chunks: list[bytes] = []
        remaining = count
        while remaining:
            try:
                data = self._sock.recv(remaining)
            except OSError as exc:
                raise RconError(f"помилка читання RCON: {exc}") from exc
            if not data:
                raise RconError("RCON-з'єднання закрито сервером")
            chunks.append(data)
            remaining -= len(data)
        return b"".join(chunks)

    def _read_packet(self) -> tuple[int, int, str]:
        (size,) = struct.unpack("<i", self._recv_exact(4))
        if size < 10 or size > 1 << 20:
            raise RconError(f"некоректний розмір RCON-пакета: {size}")
        data = self._recv_exact(size)
        packet_id, packet_type = struct.unpack("<ii", data[:8])
        body = data[8:-2].decode("utf-8", errors="replace")
        return packet_id, packet_type, body

    def _send(self, packet_id: int, packet_type: int, body: str) -> None:
        assert self._sock is not None
        try:
            self._sock.sendall(encode_packet(packet_id, packet_type, body))
        except OSError as exc:
            raise RconError(f"помилка запису RCON: {exc}") from exc

    def _authenticate(self) -> None:
        packet_id = next(self._ids)
        self._send(packet_id, SERVERDATA_AUTH, self._password)
        # Некоторые серверы шлют перед ответом на авторизацию пустой RESPONSE_VALUE — пропускаем.
        while True:
            reply_id, reply_type, _ = self._read_packet()
            if reply_type == SERVERDATA_AUTH_RESPONSE:
                if reply_id == -1:
                    raise RconAuthError("невірний пароль RCON")
                return

    # --- команды --------------------------------------------------------------------------------

    def command(self, text: str) -> str:
        """Выполняет консольную команду и возвращает ответ сервера."""
        if self._sock is None:
            self.connect()
        packet_id = next(self._ids)
        self._send(packet_id, SERVERDATA_EXECCOMMAND, text)
        while True:
            reply_id, reply_type, body = self._read_packet()
            if reply_type == SERVERDATA_RESPONSE_VALUE and reply_id == packet_id:
                return body.rstrip("\n")

    def remote_call(self, function: str, *args: Any) -> str:
        """remote.call("factorio_ai", function, ...). Результат (строка) возвращается через rcon.print."""
        return self.command(remote_call_command(function, *args))

    def reply(self, text: str) -> None:
        """Ответ ассистента в общий игровой чат с префиксом [AI]."""
        self.remote_call("reply", text)

    def execute(self, action: dict[str, Any] | str) -> str:
        """Команда мода в виде JSON: {"action": "say", "text": "..."} / {"action": "ping"}."""
        payload = action if isinstance(action, str) else json.dumps(action, ensure_ascii=False)
        return self.remote_call("execute", payload)

    def ping(self) -> bool:
        return self.execute({"action": "ping"}) == "pong"

    def export_prototypes(self) -> None:
        """Просит мод выполнить экспорт прототипов (то же, что /ai-export в игре)."""
        self.command("/ai-export")

import json
import struct

import pytest

from backend.bridge import RconAuthError, RconClient, RconError
from backend.bridge.rcon import encode_packet, lua_string


class FakeRconSocket:
    """Мок сокета: разбирает пакеты клиента и отвечает как сервер Factorio."""

    def __init__(self, password: str = "secret", responder=None, chunk: int | None = None):
        self.password = password
        self.responder = responder or (lambda cmd: "")
        self.chunk = chunk  # отдавать recv() маленькими кусками (проверка склейки)
        self.inbox = b""
        self.outbox = bytearray()
        self.commands: list[str] = []
        self.closed = False
        self.extra_empty_before_auth = False

    # --- интерфейс сокета ---
    def sendall(self, data: bytes) -> None:
        self.inbox += data
        while len(self.inbox) >= 4:
            (size,) = struct.unpack("<i", self.inbox[:4])
            if len(self.inbox) < 4 + size:
                return
            body = self.inbox[4 : 4 + size]
            self.inbox = self.inbox[4 + size :]
            packet_id, packet_type = struct.unpack("<ii", body[:8])
            text = body[8:-2].decode("utf-8")
            self._handle(packet_id, packet_type, text)

    def recv(self, count: int) -> bytes:
        if not self.outbox:
            return b""
        take = min(count, self.chunk or count)
        data = bytes(self.outbox[:take])
        del self.outbox[:take]
        return data

    def close(self) -> None:
        self.closed = True

    # --- логика сервера ---
    def _reply(self, packet_id: int, packet_type: int, text: str) -> None:
        self.outbox += encode_packet(packet_id, packet_type, text)

    def _handle(self, packet_id: int, packet_type: int, text: str) -> None:
        if packet_type == 3:  # авторизация
            if self.extra_empty_before_auth:
                self._reply(packet_id, 0, "")
            self._reply(packet_id if text == self.password else -1, 2, "")
        elif packet_type == 2:  # команда
            self.commands.append(text)
            self._reply(packet_id, 0, self.responder(text))


def make_client(sock: FakeRconSocket, **kwargs) -> RconClient:
    return RconClient("127.0.0.1", 27015, "secret", socket_factory=lambda addr, timeout: sock, **kwargs)


def test_encode_packet_layout():
    packet = encode_packet(7, 2, "hi")

    size, packet_id, packet_type = struct.unpack("<iii", packet[:12])
    assert size == 10 + 2
    assert (packet_id, packet_type) == (7, 2)
    assert packet[12:] == b"hi\x00\x00"
    assert len(packet) == 4 + size


def test_encode_packet_rejects_huge_body():
    with pytest.raises(RconError):
        encode_packet(1, 2, "x" * 5000)


def test_lua_string_escaping():
    assert lua_string('a"b\\c\nd') == '"a\\"b\\\\c\\nd"'
    assert lua_string("Привіт") == '"Привіт"'


def test_connect_and_auth_success():
    sock = FakeRconSocket()
    client = make_client(sock)

    client.connect()

    assert client.connected
    client.close()
    assert sock.closed and not client.connected


def test_auth_failure_raises_and_closes():
    sock = FakeRconSocket(password="other")
    client = make_client(sock)

    with pytest.raises(RconAuthError):
        client.connect()

    assert sock.closed and not client.connected


def test_auth_skips_empty_response_value_packet():
    sock = FakeRconSocket()
    sock.extra_empty_before_auth = True

    with make_client(sock) as client:
        assert client.connected


def test_connection_refused_is_rcon_error():
    def refuse(address, timeout):
        raise ConnectionRefusedError("refused")

    client = RconClient(socket_factory=refuse)

    with pytest.raises(RconError, match="підключитися"):
        client.connect()


def test_command_returns_server_text():
    sock = FakeRconSocket(responder=lambda cmd: "pong\n")

    with make_client(sock) as client:
        assert client.command("/time") == "pong"
    assert sock.commands == ["/time"]


def test_reply_builds_remote_call_with_escaped_text():
    sock = FakeRconSocket()

    with make_client(sock) as client:
        client.reply('Скажи "привіт"\nдругий рядок')

    assert sock.commands == [
        '/silent-command rcon.print(remote.call("factorio_ai", "reply", "Скажи \\"привіт\\"\\nдругий рядок"))'
    ]


def test_execute_sends_json_payload_and_returns_result():
    sock = FakeRconSocket(responder=lambda cmd: "ok")

    with make_client(sock) as client:
        result = client.execute({"action": "say", "text": "Привіт"})

    assert result == "ok"
    command = sock.commands[0]
    assert command.startswith('/silent-command rcon.print(remote.call("factorio_ai", "execute", "')
    payload = command.split('"execute", ', 1)[1][:-2]  # зрізати `))`
    # зворотне розекранування лапок/слешів Lua-літерала
    decoded = json.loads(payload)
    assert json.loads(decoded) == {"action": "say", "text": "Привіт"}


def test_ping():
    pong = FakeRconSocket(responder=lambda cmd: "pong")
    other = FakeRconSocket(responder=lambda cmd: "error: unknown action")

    with make_client(pong) as client:
        assert client.ping() is True
    with make_client(other) as client:
        assert client.ping() is False


def test_export_prototypes_sends_command():
    sock = FakeRconSocket()

    with make_client(sock) as client:
        client.export_prototypes()

    assert sock.commands == ["/ai-export"]


def test_reads_response_split_into_small_chunks():
    sock = FakeRconSocket(responder=lambda cmd: "відповідь " * 20, chunk=3)

    with make_client(sock) as client:
        assert client.command("/x") == ("відповідь " * 20).rstrip("\n")


def test_server_closing_connection_raises():
    sock = FakeRconSocket()
    client = make_client(sock)
    client.connect()
    sock.sendall = lambda data: None  # сервер не ответит, recv вернёт b""

    with pytest.raises(RconError, match="закрито"):
        client.command("/x")


def test_command_connects_lazily():
    sock = FakeRconSocket(responder=lambda cmd: "ok")
    client = make_client(sock)

    assert client.command("/x") == "ok"
    assert client.connected

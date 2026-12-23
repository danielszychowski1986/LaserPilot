import threading

import pytest

from laserpilot.ruida import protocol as p
from laserpilot.ruida.link import Aborted, RuidaLink
from laserpilot.ruida.simulator import SimMachine, SimServer
from laserpilot.ruida.transport import LinkError, TcpTransport, UdpTransport, UsbTransport

pytestmark = pytest.mark.sim


def test_swizzle_roundtrip_all_magic():
    data = bytes(range(256))
    for m in range(256):
        s = p.Swizzler(m)
        assert s.decode(s.encode(data)) == data
        assert p.magic_from_ack(s.encode(bytes((p.ACK,)))[0]) == m


def test_known_vectors():
    # wartości z publicznych zrzutów RDWorks (ruida-laser)
    assert p.enc35(452840) == bytes.fromhex("00001b5168")
    assert p.enc35(126800) == bytes.fromhex("0000075e50")
    assert p.cut_rel(-8191, 8191) == bytes.fromhex("a940013f7f")
    assert p.move_rel(4000, -4000) == bytes.fromhex("891f206060")
    assert p.enc_power(60) in (bytes.fromhex("4c65"), bytes.fromhex("4c66"))
    assert p.Swizzler(0x88).encode(b"\xCC") == b"\xC6"     # znany bajt ACK
    assert p.Swizzler(0x88).encode(b"\xCD") == b"\x46"     # znany bajt błędu sumy


def test_signed_numbers():
    for v in (0, 1, -1, 8191, -8191, 900000, -900000, 2**31 - 1, -2**31):
        assert p.dec35(p.enc35(v)) == v
        if abs(v) <= 8191:
            assert p.dec14(p.enc14(v)) == v


def test_chunks_never_split_commands():
    cmds = [p.cut_abs(i, -i) for i in range(1000)]
    parts = list(p.chunks(cmds))
    assert all(len(x) <= p.CHUNK for x in parts)
    assert all(x[0] & 0x80 for x in parts)
    assert b"".join(parts) == b"".join(cmds)


class FakeSerial:
    """Port COM podłączony wprost do symulatora (USB nie wysyła ACK)."""
    def __init__(self, machine):
        self.m, self.buf, self.timeout = machine, bytearray(), 0.1

    def write(self, data):
        for r in self.m.packet(data, False)[1:]:
            self.buf += r

    def read(self, n=1):
        out = bytes(self.buf[:n]); del self.buf[:n]
        return out

    @property
    def in_waiting(self): return len(self.buf)
    def reset_input_buffer(self): self.buf.clear()
    def close(self): pass


@pytest.fixture(params=[0x88, 0x11, 0x38, 0x10, 0x77])
def server(request):
    s = SimServer(SimMachine(magic=request.param, speedup=50))
    s.start()
    yield s
    s.stop()


@pytest.mark.parametrize("kind", ["udp", "tcp", "usb"])
def test_link(server, kind):
    m = server.m
    if kind == "usb" and m.sw.magic not in p.KNOWN_MAGIC:
        pytest.skip("USB nie ma ACK, więc wykrywamy tylko znane warianty")
    t = {"udp": lambda: UdpTransport("127.0.0.1"), "tcp": lambda: TcpTransport("127.0.0.1"),
         "usb": lambda: UsbTransport("COMx", FakeSerial(m))}[kind]()
    link = RuidaLink(t)
    try:
        info = link.handshake()
        assert info["magic"] == m.sw.magic
        assert info["model"] == "RDC6442S"
        assert info["bed"] == (900, 600)
        assert info["version"].startswith("SYMULATOR")
        link.send([p.set_speed(500), p.jog_xy(100000, 50000)])
        m._thread.join(5)
        st = link.status()
        assert (st["x"], st["y"]) == (100, 50) and not st["moving"]
        link.send(p.jog_axis("x", -25000))
        m._thread.join(5)
        assert link.status()["x"] == 75
        job = [p.REF_MACHINE, p.START] + [p.cut_abs(i, i) for i in range(3000)] + [p.EOF]
        link.upload("test ąę-1", job)
        link.upload("DRUGI", job)
        assert link.list_files() == [(1, "TEST-1"), (2, "DRUGI")]
        assert m.files[0][1] == b"".join(job)
        link.send(p.file_delete(1))
        assert link.list_files() == [(1, "DRUGI")]
        link.write_mem(0x0231, 123000)
        assert link.read_mem(0x0231) == 123000
    finally:
        link.close()


def test_abort_and_no_answer():
    s = SimServer(); s.start()
    link = RuidaLink(UdpTransport("127.0.0.1"), timeout=0.3)
    ev = threading.Event(); ev.set()
    with pytest.raises(Aborted):
        link.send([p.move_abs(1, 1)], abort=ev)
    s.stop()
    with pytest.raises(LinkError):
        link.handshake()
    link.close()


@pytest.mark.parametrize("code", [b"\xCF", b"\xCD"])
def test_rejected_packet_is_retried(code):
    s = SimServer(); s.start()
    orig, n = s.m.packet, [0]
    def flaky(raw, chk):
        n[0] += 1
        return [s.m.sw.encode(code)] if n[0] == 1 else orig(raw, chk)
    s.m.packet = flaky
    link = RuidaLink(UdpTransport("127.0.0.1"))
    link.send(p.set_speed(42))
    assert s.m.speed == 42
    link.close(); s.stop()

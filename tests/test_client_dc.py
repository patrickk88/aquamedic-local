"""PumpClient / async_probe against a simulated pump (Issue #1, DC Runner 2.3). Needs only the standard library.
Run: python3 tests/test_client_dc.py"""
import asyncio, importlib.util, pathlib, struct, sys, types

ROOT = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "aquamedic_local"
pkg = types.ModuleType("aquamedic_local"); pkg.__path__ = [str(ROOT)]; sys.modules["aquamedic_local"] = pkg
def load(name):
    spec = importlib.util.spec_from_file_location(f"aquamedic_local.{name}", ROOT / f"{name}.py")
    mod = importlib.util.module_from_spec(spec); sys.modules[spec.name] = mod; spec.loader.exec_module(mod); return mod
pr = load("protocol"); client = load("client")
client.CONNECT_TIMEOUT = 1.0
PORT = 22416

def info_payload(pk: str) -> bytes:
    return b"00ESP82604020B25030000010303000000000002" + b"\x00" * 11 + b" " + pk.encode()

async def fake_pump(pk: str, answer_0090: bytes | None, answer_0093: bytes | None, seen: list):
    async def handle(reader, writer):
        buf = pr.PacketBuffer()
        while True:
            data = await reader.read(4096)
            if not data:
                break
            for cmd, payload in buf.feed(data):
                seen.append(cmd)
                if cmd == pr.CMD_PASSCODE_REQ:
                    writer.write(pr.build_packet(pr.CMD_PASSCODE_RESP, struct.pack(">H", 10) + b"abcdefghij"))
                elif cmd == pr.CMD_LOGIN_REQ:
                    writer.write(pr.build_packet(pr.CMD_LOGIN_RESP, b"\x00"))
                elif cmd == pr.CMD_INFO_REQ:
                    writer.write(pr.build_packet(pr.CMD_INFO_RESP, info_payload(pk)))
                elif cmd == pr.CMD_P0_READ and answer_0090 is not None:
                    writer.write(pr.build_packet(pr.CMD_P0_REPORT, answer_0090))
                elif cmd == pr.CMD_P0_SEND and answer_0093 is not None:
                    writer.write(pr.build_packet(pr.CMD_P0_REPLY, payload[:4] + answer_0093))
                elif cmd == pr.CMD_PING:
                    writer.write(pr.build_packet(pr.CMD_PONG))
            await writer.drain()
        writer.close()
    return await asyncio.start_server(handle, "127.0.0.1", PORT)

async def main():
    pr.TCP_PORT = PORT
    short = bytes([0b0000_0001, 65, 5])
    # 1 - DC Runner answers only 0x0090 with a short block: probe gets it, client decodes it
    seen = []
    srv = await fake_pump(pr.PRODUCT_DC_RUNNER, bytes([3]) + short, None, seen)
    info = await client.async_probe("127.0.0.1", timeout=1.0)
    assert info["status"] == short and info["product_key"] == pr.PRODUCT_DC_RUNNER, info
    assert pr.CMD_P0_READ in seen and pr.CMD_P0_SEND in seen
    got = []
    c = client.PumpClient("127.0.0.1", pr.PRODUCT_DC_RUNNER, "abcdefghij", got.append, lambda v: None)
    t = asyncio.create_task(c.run())
    for _ in range(40):
        if got:
            break
        await asyncio.sleep(0.05)
    assert got and got[0]["speed"] == 65 and got[0]["power"] is True, got
    await c.stop(); t.cancel(); srv.close(); await srv.wait_closed()
    print("ok  DC Runner: short status via 0x0090 taken by probe and client")

    # 2 - DC Runner answers nothing understood: setup goes on (status None), packets kept
    seen = []
    srv = await fake_pump(pr.PRODUCT_DC_RUNNER, bytes([7, 1, 2, 3]), None, seen)
    info = await client.async_probe("127.0.0.1", timeout=1.0)
    assert info["status"] is None and info["unmatched"] and info["unmatched"][0]["cmd"] == "0x0091", info
    srv.close(); await srv.wait_closed()
    print("ok  DC Runner: no readable status -> setup not blocked, packets kept for the diagnostics")

    # 3 - EcoDrift without status: NoStatus (own error message), and 0x0090 is never sent to it
    seen = []
    srv = await fake_pump(pr.PRODUCT_ECODRIFT, None, None, seen)
    try:
        await client.async_probe("127.0.0.1", timeout=1.0)
    except client.NoStatus:
        pass
    else:
        raise AssertionError("EcoDrift without status must raise NoStatus")
    assert pr.CMD_P0_READ not in seen, seen
    srv.close(); await srv.wait_closed()
    print("ok  EcoDrift: no status -> NoStatus, no 0x0090 sent")

asyncio.run(main())
print("client tests passed")

"""Loopback test on temporary MIDI ports with a different name; does not need Logic."""
import ctypes as C, json, os, subprocess, sys, time
os.environ["LOGIC_MCP_PORT"] = "Claude Logic TEST"
import server as s

s.S.open()
cm, got = s.S.midi.cm, []
proc_t = type(s.S.midi.proc)
def read(pl, a, b):
    n = C.c_uint16.from_address(pl + 12).value
    got.append(C.string_at(pl + 14, n))
proc = proc_t(read)
client, inp, out = C.c_uint32(), C.c_uint32(), C.c_uint32()
cm.MIDIInputPortCreate.argtypes = [C.c_uint32, C.c_void_p, proc_t, C.c_void_p, C.c_void_p]
cm.MIDIOutputPortCreate.argtypes = [C.c_uint32, C.c_void_p, C.c_void_p]
cm.MIDIPortConnectSource.argtypes = [C.c_uint32, C.c_uint32, C.c_void_p]
cm.MIDISend.argtypes = [C.c_uint32, C.c_uint32, C.c_char_p]
assert not cm.MIDIClientCreate(s.S.midi._s("fake logic"), None, None, C.byref(client))
assert not cm.MIDIInputPortCreate(client, s.S.midi._s("in"), proc, None, C.byref(inp))
assert not cm.MIDIOutputPortCreate(client, s.S.midi._s("out"), C.byref(out))
assert not cm.MIDIPortConnectSource(inp, s.S.midi.src, None)
time.sleep(0.3)
def logic(data):
    assert not cm.MIDISend(out, s.S.midi.dst, s.S.midi.packet(data)); time.sleep(0.15)

def lcd(off, text): logic(b"\xf0\x00\x00\x66\x14\x12" + bytes([off]) + text.encode() + b"\xf7")
lcd(0, "Base   Voce   "); lcd(63, "-3,8 dB")
logic(bytes([0x90, 0x11, 0x7F, 0x90, 0x5E, 0x7F]))
logic(bytes([0xE1, 0x00, 0x60]))
st = s.status({})
assert st["channels"][1]["name"] == "Voce" and st["channels"][1]["lcd_value"] == "-3,8 dB", st["channels"][1]
assert st["channels"][1]["muted"] and st["playing"] and st["channels"][1]["fader_raw"] == 0x3000
print("lettura da Logic: ok")

got.clear(); s.transport({"action": "record"})
assert got == [bytes([0x90, 0x5F, 0x7F]), bytes([0x90, 0x5F, 0])], got
got.clear(); s.channel({"control": "mute", "channel": 2, "on": True}); assert got == [], got  # already muted
s.channel({"control": "solo", "channel": 2, "on": True}); assert got[0] == bytes([0x90, 0x09, 0x7F]), got
print("comandi verso Logic: ok")

# fake fader: dB is linear in the fader value
import threading
import queue, threading
moves = queue.Queue()
def fake(pl, a, b):
    p = pl + 4
    for _ in range(C.c_uint32.from_address(pl).value):
        n = C.c_uint16.from_address(p + 8).value; m = C.string_at(p + 10, n); p = (p + 10 + n + 3) & ~3
        for i in range(len(m) - 2):
            if m[i] == 0xE1: moves.put(m[i + 1] | m[i + 2] << 7)
def answer():
    while True:
        lcd(63, ("%+.1f dB" % (moves.get() / 16383 * 66 - 60)).replace(".", ",").ljust(9))
threading.Thread(target=answer, daemon=True).start()
p2 = proc_t(fake); inp2 = C.c_uint32()
assert not cm.MIDIInputPortCreate(client, s.S.midi._s("in2"), p2, None, C.byref(inp2))
assert not cm.MIDIPortConnectSource(inp2, s.S.midi.src, None)
assert s.parse_db("0      0") is None and s.parse_db("-12,5 dB") == -12.5
r = s.set_volume({"channel": 2, "db": -5.0}); assert abs(r["db"] + 5) <= 0.15, r
print("volume in dB (fader simulato): ok", r["db"])

# protocol, via a real subprocess, and the single-owner lock
env = dict(os.environ)
msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "logic_status"}}]
if len(sys.argv) > 1:
    msgs.append({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                 "params": {"name": "analyze_audio", "arguments": {"path": sys.argv[1]}}})
p = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.py")],
                   input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True, text=True, env=env, timeout=120)
res = [json.loads(l) for l in p.stdout.splitlines()]
assert [r["id"] for r in res][:3] == [1, 2, 3], p.stdout + p.stderr
print("protocollo MCP: ok,", len(res[1]["result"]["tools"]), "strumenti")
assert res[2]["result"]["isError"] and "Another session" in res[2]["result"]["content"][0]["text"], res[2]
print("seconda copia rifiutata: ok")
if len(res) > 3:
    print("analisi audio:", res[3]["result"]["content"][0]["text"])

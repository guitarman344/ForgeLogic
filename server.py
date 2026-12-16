#!/usr/bin/env python3
"""MCP server for Logic Pro 13 using a virtual Mackie Control. No accessibility, no polling.

Logic pushes its state (LCD, LEDs, faders, time display) to us over MIDI; we press
buttons the way a hardware surface would. Only one instance can own the surface.
"""
import ctypes as C, ctypes.util, fcntl, json, os, re, struct, subprocess, sys, tempfile, threading, time, wave

PORT = os.environ.get("LOGIC_MCP_PORT", "Claude Logic")
LOCK = os.path.join(tempfile.gettempdir(), "logic-mcu-%s.lock" % PORT.replace(" ", "-"))

# ---------------------------------------------------------------- CoreMIDI
class Midi:
    def __init__(self, name, on_bytes):
        self.cm = C.CDLL(ctypes.util.find_library("CoreMIDI"))
        cf = self.cf = C.CDLL(ctypes.util.find_library("CoreFoundation"))
        cf.CFStringCreateWithCString.restype = C.c_void_p
        cf.CFStringCreateWithCString.argtypes = [C.c_void_p, C.c_char_p, C.c_uint32]
        proc_t = C.CFUNCTYPE(None, C.c_void_p, C.c_void_p, C.c_void_p)

        def read(pktlist, _a, _b):
            count = C.c_uint32.from_address(pktlist).value
            p = pktlist + 4
            for _ in range(count):
                n = C.c_uint16.from_address(p + 8).value
                on_bytes(C.string_at(p + 10, n))
                p = (p + 10 + n + 3) & ~3

        self.proc = proc_t(read)  # keep a reference alive
        self.client, self.src, self.dst = C.c_uint32(), C.c_uint32(), C.c_uint32()
        cm = self.cm
        cm.MIDIClientCreate.argtypes = [C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p]
        cm.MIDISourceCreate.argtypes = [C.c_uint32, C.c_void_p, C.c_void_p]
        cm.MIDIDestinationCreate.argtypes = [C.c_uint32, C.c_void_p, proc_t, C.c_void_p, C.c_void_p]
        cm.MIDIReceived.argtypes = [C.c_uint32, C.c_char_p]
        cm.MIDIObjectSetIntegerProperty.argtypes = [C.c_uint32, C.c_void_p, C.c_int32]
        self._ok(cm.MIDIClientCreate(self._s(name), None, None, C.byref(self.client)))
        self._ok(cm.MIDISourceCreate(self.client, self._s(name), C.byref(self.src)))
        self._ok(cm.MIDIDestinationCreate(self.client, self._s(name), self.proc, None, C.byref(self.dst)))
        # stable ids, so Logic remembers the surface between runs
        base = 0x434C0000 + sum(name.encode())
        cm.MIDIObjectSetIntegerProperty(self.src, self._s("uniqueID"), base)
        cm.MIDIObjectSetIntegerProperty(self.dst, self._s("uniqueID"), base + 1)

    def _s(self, text):
        return self.cf.CFStringCreateWithCString(None, text.encode(), 0x08000100)

    @staticmethod
    def _ok(status):
        if status:
            raise RuntimeError("CoreMIDI error %d" % status)

    @staticmethod
    def packet(data):
        return struct.pack("<IQH", 1, 0, len(data)) + data

    def send(self, data):
        self._ok(self.cm.MIDIReceived(self.src, self.packet(data)))


# ---------------------------------------------------------------- surface state
class Surface:
    def __init__(self):
        self.lcd = bytearray(b" " * 112)
        self.leds, self.faders, self.digits = {}, {}, [" "] * 10
        self.last_rx = 0.0
        self.lcd_writes = 0
        self.flips = {}  # record-ready LEDs blink, so remember when they changed
        self.since = 0.0
        self.buf = b""
        self.midi = None
        self.lockfile = None
        self.known_names = [""] * 8

    def names(self):
        """Track names; while Logic overlays a label such as 'Volume' or 'Mute', keep the last good ones."""
        row = [self.cell(0, c) for c in range(1, 9)]
        overlay = re.search(r"Volume|Mute|Solo|Abilita|Record|Selezio|Selecti|Pan/Sur|aramete|^Ins1Pl|^LoCutF|^Pan +-",
                            self.lcd[:56].decode("latin-1"))
        if not overlay:
            self.known_names = row
        return self.known_names

    def open(self):
        if self.midi:
            return
        self.lockfile = open(LOCK, "w")
        try:
            fcntl.flock(self.lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lockfile.close()
            raise RuntimeError("Another session already controls Logic through this server.")
        self.midi = Midi(PORT, self.feed)
        self.since = time.time()

    def feed(self, data):
        """Parse a stream of MIDI bytes coming from Logic (sysex may be split)."""
        data = self.buf + data
        i, n = 0, len(data)
        while i < n:
            st = data[i]
            if st == 0xF0:
                end = data.find(b"\xf7", i)
                if end < 0:
                    break
                self._sysex(data[i:end + 1])
                i = end + 1
                continue
            if st < 0x80 or st >= 0xF8:
                i += 1
                continue
            size = 2 if 0xC0 <= st < 0xE0 else 3
            if i + size > n:
                break
            self._short(data[i:i + size])
            i += size
        self.buf = data[i:]
        self.last_rx = time.time()

    def _sysex(self, msg):
        if len(msg) > 8 and msg[1:5] == b"\x00\x00\x66\x14" and msg[5] == 0x12:
            off, text = msg[6], msg[7:-1]
            text = text[: max(0, 112 - off)]
            self.lcd[off:off + len(text)] = text
            self.lcd_writes += 1

    def _short(self, m):
        kind = m[0] & 0xF0
        if kind in (0x90, 0x80):
            value = m[2] if kind == 0x90 else 0
            if m[1] < 8 and bool(value) != bool(self.leds.get(m[1], 0)):
                self.flips[m[1]] = [t for t in self.flips.get(m[1], []) if time.time() - t < 3] + [time.time()]
            self.leds[m[1]] = value
        elif kind == 0xE0:
            self.faders[m[0] & 0x0F] = m[1] | (m[2] << 7)
        elif kind == 0xB0 and 0x40 <= m[1] <= 0x49:
            v = m[2] & 0x3F
            self.digits[0x49 - m[1]] = chr(v + 0x40 if v < 0x20 else v)

    def cell(self, row, ch):
        start = row * 56 + 7 * (ch - 1)
        return self.lcd[start:start + 7].decode("latin-1").strip()

    def require(self):
        self.open()
        deadline = time.time() + 5
        while len(self.faders) < 8 and time.time() < deadline:
            time.sleep(0.1)  # Logic takes a few seconds to send its state to a new connection
        if not self.last_rx:
            self.press(0x31)  # nudge: one channel right and back makes Logic redraw the surface
            time.sleep(1.0)
            self.press(0x30)
            time.sleep(2.0)
        self.names()
        if not self.last_rx:
            raise RuntimeError(
                "Logic has not talked to the surface. In Logic: Control Surfaces > Setup > New > Install > "
                "Mackie Control > Add, then set both its Output Port and Input Port to '%s'." % PORT)

    def press(self, note):
        self.midi.send(bytes([0x90, note, 0x7F]))
        time.sleep(0.03)
        self.midi.send(bytes([0x90, note, 0x00]))
        time.sleep(0.15)


S = Surface()
TRANSPORT = {"play": 0x5E, "stop": 0x5D, "record": 0x5F, "rewind": 0x5B, "forward": 0x5C}
CHANNEL = {"arm": 0x00, "solo": 0x08, "mute": 0x10, "select": 0x18}
BANK = {"bank_left": 0x2E, "bank_right": 0x2F, "channel_left": 0x30, "channel_right": 0x31}


def lit(note):
    return S.leds.get(note, 0) > 0


BLINK_WINDOW = 1.8


def arm_state(ch):
    """'armed' (LED blinking), 'ready' (steady: selected track records anyway) or 'off'."""
    time.sleep(max(0, S.since + BLINK_WINDOW - time.time()))
    now = time.time()
    if len([t for t in S.flips.get(ch - 1, []) if now - t < BLINK_WINDOW]) >= 2:
        return "armed"
    return "ready" if lit(ch - 1) else "off"


def status(_):
    S.require()
    arms = {c: arm_state(c) for c in range(1, 9)}
    names = S.names()
    return {
        "time_display": "".join(S.digits).strip(),
        "playing": lit(0x5E), "recording": lit(0x5F),
        "channels": [{
            "channel": c, "name": names[c - 1], "lcd_value": S.cell(1, c),
            "armed": arms[c] == "armed", "record_ready": arms[c] == "ready", "solo": lit(0x08 + c - 1), "muted": lit(0x10 + c - 1),
            "selected": lit(0x18 + c - 1), "fader_raw": S.faders.get(c - 1),
        } for c in range(1, 9)],
        "seconds_since_last_message": round(time.time() - S.last_rx, 1),
    }


def transport(a):
    S.require()
    action = a["action"]
    if action == "go_to_start":
        # Stop while stopped returns to the project start
        S.press(TRANSPORT["stop"])
        S.press(TRANSPORT["stop"])
    else:
        S.press(TRANSPORT[action])
    time.sleep(0.2)
    return {"playing": lit(0x5E), "recording": lit(0x5F), "time_display": "".join(S.digits).strip()}


def channel(a):
    S.require()
    kind, ch, want = a["control"], int(a["channel"]), a.get("on")
    if not 1 <= ch <= 8:
        raise ValueError("channel must be 1-8 (use bank to reach others)")
    note = CHANNEL[kind] + ch - 1
    name = S.names()[ch - 1]
    if kind == "arm":
        state = arm_state(ch)
        if want is None or bool(want) != (state == "armed"):
            S.press(note)
            time.sleep(BLINK_WINDOW + 1.2)  # blinking starts with a delay
            state = arm_state(ch)
        return {"channel": ch, "name": name, "arm": state == "armed", "state": state}
    if want is None or bool(want) != lit(note):
        expected = not lit(note)
        S.press(note)
        deadline = time.time() + 2.5  # Logic may take a moment to update the LED
        while lit(note) != expected and time.time() < deadline:
            time.sleep(0.05)
    return {"channel": ch, "name": name, kind: lit(note)}


def bank(a):
    S.require()
    S.press(BANK[a["direction"]])
    time.sleep(0.3)
    return {"names": S.names()}


def parse_db(text):
    """Only text carrying 'dB' counts: the LCD normally shows pan values, which are not volumes."""
    if re.search(r"-\s*(\u221e|inf|oo)\s*dB", text, re.I):
        return -144.0
    m = re.search(r"([-+]?\d+(?:[.,]\d+)?)\s*dB", text)
    return float(m.group(1).replace(",", ".")) if m else None


def lcd_db():
    # Logic prints the touched fader's value across cells, so read the whole second line
    return parse_db(S.lcd[56:].decode("latin-1"))


def set_volume(a):
    """Closed loop: move the motor fader and read the dB value Logic prints on the LCD."""
    S.require()
    ch, target = int(a["channel"]), float(a["db"])
    if not 1 <= ch <= 8 or not -60 <= target <= 6:
        raise ValueError("channel 1-8 and db between -60 and +6")
    original = S.faders.get(ch - 1)
    if original is None:
        raise RuntimeError("Fader position unknown: change bank and come back so Logic sends it.")
    name = S.names()[ch - 1]
    move = lambda v: S.midi.send(bytes([0xE0 + ch - 1, v & 0x7F, v >> 7]))
    touch = lambda on: S.midi.send(bytes([0x90, 0x68 + ch - 1, 0x7F if on else 0]))
    lo, hi, got, done = 0, 16383, None, False
    touch(True)
    time.sleep(0.4)
    try:
        for _ in range(15):
            mid = (lo + hi) // 2
            seen = S.lcd_writes
            move(mid)
            deadline = time.time() + 0.6
            while S.lcd_writes == seen and time.time() < deadline:
                time.sleep(0.02)  # wait for a fresh value, never trust the old one
            time.sleep(0.05)
            got = lcd_db()
            if got is None:
                break
            if abs(got - target) <= 0.15:
                done = True
                break
            lo, hi = (mid + 1, hi) if got < target else (lo, mid - 1)
            if lo > hi:
                break
        if not done:
            move(original)  # never leave a fader somewhere unintended
    finally:
        touch(False)
    if not done:
        raise RuntimeError("Could not reach %.1f dB (LCD showed %r); fader restored." % (target, S.lcd[56:].decode("latin-1").strip()))
    return {"channel": ch, "name": name, "db": got}


# ---------------------------------------------------------------- plug-ins and EQ
ASSIGN_PAN, ASSIGN_PLUGIN, ASSIGN_EQ = 0x2A, 0x2B, 0x2C
PAGE_PREV, PAGE_NEXT = 0x62, 0x63


def row(i):
    return S.lcd[i * 56:(i + 1) * 56].decode("latin-1")


def settle(quiet=0.4, timeout=4.0):
    """Wait until Logic stops redrawing and the transient 'Page n/m' overlay is gone."""
    end, seen, since = time.time() + timeout, None, time.time()
    while time.time() < end:
        if S.lcd_writes != seen:
            seen, since = S.lcd_writes, time.time()
        elif time.time() - since >= quiet and not re.search(r"ge \d+/\d+", row(0)):
            return
        time.sleep(0.05)


def cells():
    return [(S.cell(0, c), S.cell(1, c)) for c in range(1, 9)]


def home():
    """Back to the multi-channel pan view, where names and volumes are shown."""
    for _ in range(3):
        S.press(ASSIGN_PAN)
        settle()
        if not (S.cell(0, 1) == "Pan" and S.cell(0, 2) == "-"):
            return


def select(ch):
    if not 1 <= ch <= 8:
        raise ValueError("channel must be 1-8 (use logic_bank to reach others)")
    name = S.names()[ch - 1]
    if not lit(CHANNEL["select"] + ch - 1):
        S.press(CHANNEL["select"] + ch - 1)
        settle()
    if not lit(CHANNEL["select"] + ch - 1):
        raise RuntimeError("Logic did not select channel %d." % ch)
    return name


def open_inserts():
    for _ in range(3):
        S.press(ASSIGN_PLUGIN)
        settle()
        if S.cell(0, 1) == "Ins1Pl":
            return [S.cell(1, c) for c in range(1, 9)]
    raise RuntimeError("Could not open the insert view.")


def open_editor(ch, target):
    """Open the parameter pages of 'eq' or of an insert slot. Never touches an empty slot."""
    home()
    name = select(ch)
    slots = open_inserts()
    if str(target).lower() == "eq":
        if not any("EQ" in x for x in slots):
            raise RuntimeError("No EQ inserted on this track (inserts: %s)." % slots)
        for _ in range(3):
            S.press(ASSIGN_EQ)
            settle()
            if S.cell(0, 1) != "Ins1Pl" and S.cell(0, 2) == "LoCutS":
                break
            for _ in range(4):  # the EQ view may open on a later page
                S.press(PAGE_PREV)
            settle()
            if S.cell(0, 2) == "LoCutS":
                break
        else:
            raise RuntimeError("Could not open the EQ parameters.")
    else:
        slot = int(target)
        if not 1 <= slot <= 8 or slots[slot - 1] in ("", "--"):
            raise ValueError("no plug-in in slot %s (inserts: %s)" % (target, slots))
        S.press(0x20 + slot - 1)
        settle()
        if S.cell(0, 1) == "Ins1Pl":
            raise RuntimeError("Could not open the plug-in in slot %d." % slot)
    for _ in range(12):
        S.press(PAGE_PREV)
    settle()
    return name


def pages():
    """Yield each parameter page, leaving it on screen for the caller."""
    previous = None
    for _ in range(16):
        now = cells()
        if now == previous:
            return
        previous = now
        yield now
        S.press(PAGE_NEXT)
        settle()


def number(text):
    m = re.search(r"[-+]?\d+(?:\.\d+)?", text.replace(",", "."))
    return float(m.group()) if m else None


def turn(col, ticks):
    """Rotate the V-pot under column col (0-7); positive is clockwise."""
    seen = S.lcd_writes
    n = min(15, abs(ticks))
    S.midi.send(bytes([0xB0, 0x10 + col, n if ticks > 0 else 0x40 | n]))
    end = time.time() + 0.6
    while S.lcd_writes == seen and time.time() < end:
        time.sleep(0.02)
    time.sleep(0.15)
    return S.cell(1, col + 1)


def seek(col, wanted):
    """Turn the knob until the LCD shows the wanted value. Returns (reached, shown)."""
    now = S.cell(1, col + 1)
    goal = number(wanted)
    if goal is None or number(now) is None:  # switches and lists: step through both directions
        for direction in (1, -1):
            stuck = 0
            for _ in range(60):
                if now.lower() == wanted.lower():
                    return True, now
                new = turn(col, direction)
                stuck = stuck + 1 if new == now else 0
                now = new
                if stuck >= 4:
                    break
        return now.lower() == wanted.lower(), now
    per_tick, ticks, stuck = None, 0, 0
    for _ in range(80):
        value = number(now)
        if value is None:
            return False, now
        error = goal - value
        if abs(error) < 1e-9:
            return True, now
        if per_tick:
            ticks = max(1, min(15, int(abs(error) / per_tick)))
        else:
            ticks = 1
        ticks = ticks if error > 0 else -ticks
        new = turn(col, ticks)
        after = number(new)
        if after is not None and after != value:
            per_tick = abs(after - value) / abs(ticks)
            stuck = 0
            # stepped past the goal by a single tick: keep the nearer of the two
            if abs(ticks) == 1 and (goal - after) * error < 0:
                if abs(goal - after) <= abs(error):
                    return True, new
                return True, turn(col, -ticks)
        else:
            stuck += 1
            if stuck >= 6:
                return False, new
        now = new
    return False, now


def list_inserts(a):
    S.require()
    home()
    name = select(int(a["channel"]))
    slots = open_inserts()
    home()
    return {"track": name, "inserts": {i + 1: v for i, v in enumerate(slots) if v not in ("", "--")}}


def read_parameters(a):
    S.require()
    try:
        name = open_editor(int(a["channel"]), a["target"])
        found = [[{"name": n, "value": v} for n, v in page if n] for page in pages()]
    finally:
        home()
    return {"track": name, "target": a["target"], "pages": found}


def set_parameter(a):
    S.require()
    wanted_name, value = a["name"].strip().lower(), str(a["value"]).strip()
    nth = int(a.get("occurrence", 1))
    try:
        track = open_editor(int(a["channel"]), a["target"])
        count = 0
        for page in pages():
            for col, (n, before) in enumerate(page):
                if n.lower() != wanted_name:
                    continue
                count += 1
                if count < nth:
                    continue
                reached, shown = seek(col, value)
                if not reached:
                    restored = seek(col, before)[1]
                    raise RuntimeError("Could not set %s to %r (got %r); restored to %r." % (n, value, shown, restored))
                return {"track": track, "parameter": n, "before": before, "after": shown}
        raise ValueError("parameter %r not found; use logic_parameters to see the names" % a["name"])
    finally:
        home()


def save(_):
    S.require()
    S.press(0x50)
    return {"sent": "save", "note": "check the project file time to confirm"}


def analyze_audio(a):
    import numpy as np
    path = os.path.expanduser(a["path"])
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "a.wav")
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@48000", "-c", "1", path, out],
                       check=True, capture_output=True)
        with wave.open(out) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(float) / 32768
    db = lambda v: round(float(20 * np.log10(v + 1e-9)), 1)
    blocks = np.array([np.sqrt(np.mean(x[i:i + 4800] ** 2)) for i in range(0, max(1, len(x) - 4800), 4800)])
    active = blocks[blocks > 0.01]
    return {"seconds": round(len(x) / 48000, 1), "peak_db": db(np.abs(x).max()),
            "clipped_samples": int((np.abs(x) > 0.999).sum()),
            "singing_rms_db": db(np.median(active)) if len(active) else None,
            "noise_floor_db": db(np.percentile(blocks, 10))}


def backup_project(a):
    src = os.path.expanduser(a["project"]).rstrip("/")
    folder = os.path.expanduser(a["destination_folder"])
    if not src.endswith(".logicx") or not os.path.isdir(src):
        raise ValueError("project must be an existing .logicx folder")
    if not os.path.isdir(folder):
        raise ValueError("destination folder is not available (disk not mounted?)")
    dst = os.path.join(folder, os.path.basename(src)) + "/"
    base = ["rsync", "-rt", "--exclude", ".DS_Store"]
    subprocess.run(base + [src + "/", dst], check=True, capture_output=True)
    diff = subprocess.run(base + ["-cn", "--itemize-changes", src + "/", dst], check=True,
                          capture_output=True, text=True).stdout.strip()
    return {"copied_to": dst, "verified_identical": not diff, "differences": diff[:500]}


def obj(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}


TOOLS = {
    "logic_status": (status, "State Logic sends to the control surface: time, transport, 8 channel strips.", obj({})),
    "logic_transport": (transport, "Play, stop, record, rewind, forward or go to start.",
                        obj({"action": {"enum": list(TRANSPORT) + ["go_to_start"]}}, ["action"])),
    "logic_channel": (channel, "Arm, solo, mute or select a visible channel (1-8).",
                      obj({"control": {"enum": list(CHANNEL)}, "channel": {"type": "integer"},
                           "on": {"type": "boolean"}}, ["control", "channel"])),
    "logic_bank": (bank, "Scroll the 8 visible channels.", obj({"direction": {"enum": list(BANK)}}, ["direction"])),
    "logic_set_volume": (set_volume, "Set a visible channel's fader to a dB value.",
                         obj({"channel": {"type": "integer"}, "db": {"type": "number"}}, ["channel", "db"])),
    "logic_inserts": (list_inserts, "Plug-ins inserted on a visible channel.",
                      obj({"channel": {"type": "integer"}}, ["channel"])),
    "logic_parameters": (read_parameters, "All parameters of the channel EQ ('eq') or of the plug-in in slot 1-8.",
                         obj({"channel": {"type": "integer"}, "target": {"type": "string"}}, ["channel", "target"])),
    "logic_set_parameter": (set_parameter,
                            "Set one EQ or plug-in parameter to a value as shown by logic_parameters (nearest step).",
                            obj({"channel": {"type": "integer"}, "target": {"type": "string"},
                                 "name": {"type": "string"}, "value": {"type": "string"},
                                 "occurrence": {"type": "integer"}}, ["channel", "target", "name", "value"])),
    "logic_save": (save, "Press the surface's Save button.", obj({})),
    "analyze_audio": (analyze_audio, "Peak, clipping, singing level and noise floor of an audio file.",
                      obj({"path": {"type": "string"}}, ["path"])),
    "backup_project": (backup_project, "Copy a .logicx project to a folder and verify by checksum.",
                       obj({"project": {"type": "string"}, "destination_folder": {"type": "string"}},
                           ["project", "destination_folder"])),
}


def handle(msg):
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    reply = lambda result: {"jsonrpc": "2.0", "id": mid, "result": result}
    if method == "initialize":
        return reply({"protocolVersion": msg["params"].get("protocolVersion", "2025-06-18"),
                      "capabilities": {"tools": {}}, "serverInfo": {"name": "forgelogic", "version": "0.1.0"}})
    if method == "ping":
        return reply({})
    if method == "tools/list":
        return reply({"tools": [{"name": n, "description": d, "inputSchema": s} for n, (_, d, s) in TOOLS.items()]})
    if method == "tools/call":
        try:
            fn = TOOLS[msg["params"]["name"]][0]
            result = fn(msg["params"].get("arguments") or {})
            return reply({"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]})
        except Exception as e:
            return reply({"content": [{"type": "text", "text": str(e)}], "isError": True})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown method"}}


def main():
    # Open the ports right away when possible, so Logic can find them in its setup window.
    try:
        S.open()
    except Exception as e:
        print(e, file=sys.stderr)
    for line in sys.stdin:
        try:
            answer = handle(json.loads(line))
        except Exception as e:
            print("bad message: %s" % e, file=sys.stderr)
            continue
        if answer:
            print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    main()

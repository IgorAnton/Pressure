#!/usr/bin/env python3
"""Holds 40 idle WebSocket clients on the chat example (127.0.0.1:8080) and checks that the
server sleeps while they are silent and answers at once when they talk: the serve loop waits
on socket readiness instead of checking on a timer. Run it with the chat example's processes
matching the regex in argv[1] (default `chat$`)."""
import base64, os, re, socket, struct, subprocess, sys, time

CLIENTS = 40

def connect(name):
    s = socket.create_connection(("127.0.0.1", 8080), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall((f"GET /ws/lobby?name={name} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        buf += s.recv(4096)
    assert buf.startswith(b"HTTP/1.1 101"), buf[:40]
    return s

def send(s, text):
    data = text.encode(); mask = os.urandom(4)
    s.sendall(bytes([0x81, 0x80 | len(data)]) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

def wait_for(s, needle, buf=b""):
    s.settimeout(2)
    while needle not in buf:
        d = s.recv(65536)
        if not d: raise SystemExit("a socket closed")
        buf += d
    return buf

def drain(s):
    s.settimeout(0.05)
    try:
        while s.recv(65536): pass
    except socket.timeout:
        pass

def cpu_seconds(pids):
    ticks = 0
    for p in pids:
        try:
            f = open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()
            ticks += int(f[11]) + int(f[12])
        except FileNotFoundError:
            pass
    return ticks / os.sysconf("SC_CLK_TCK")

pattern = sys.argv[1] if len(sys.argv) > 1 else "chat$"
pids = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True).stdout.split()
clients = [connect(f"idle{i}") for i in range(CLIENTS)]
time.sleep(1)
for c in clients: drain(c)
failed = False

if os.path.exists("/proc/self/stat"):
    before = cpu_seconds(pids); t0 = time.time()
    time.sleep(5)
    per_proc_ms = 1000 * (cpu_seconds(pids) - before) / (time.time() - t0) / max(len(pids), 1)
    # Sleeping on readiness costs ~1 ms of CPU a second per process; a 5 ms timer costs ~8.
    print(f"idle: {CLIENTS} sockets over {len(pids)} processes use {per_proc_ms:.2f} ms CPU/s each")
    if per_proc_ms > 4:
        print("FAIL: the server spins while the sockets are idle"); failed = True

# One client's own message comes back from its room: a wait on a timer shows up here.
a = clients[0]
times = []
for i in range(40):
    t = time.perf_counter(); send(a, f"ping{i}")
    wait_for(a, f"ping{i}".encode())
    times.append((time.perf_counter() - t) * 1000)
times.sort()
print(f"round trip: median {times[len(times)//2]:.2f} ms, p90 {times[len(times)*9//10]:.2f} ms")
if times[len(times)//2] > 3:
    print("FAIL: answers wait for a timer"); failed = True
sys.exit(1 if failed else 0)

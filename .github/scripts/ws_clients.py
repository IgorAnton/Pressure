#!/usr/bin/env python3
"""Connects 12 WebSocket clients to the chat example on 127.0.0.1:8080, sends two messages,
and checks that every client gets both, whichever server process it landed on."""
import base64, os, socket, struct, sys, time

def connect(name):
    s = socket.create_connection(("127.0.0.1", 8080), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall((f"GET /ws/lobby?name={name} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        buf += s.recv(4096)
    head, rest = buf.split(b"\r\n\r\n", 1)
    assert head.startswith(b"HTTP/1.1 101"), head
    return [s, rest]

def frames(c, until):
    s, buf = c
    out = []
    s.settimeout(0.2)
    while time.time() < until:
        while len(buf) >= 2:
            n = buf[1] & 0x7F; at = 2
            if n == 126:
                if len(buf) < 4: break
                n = struct.unpack(">H", buf[2:4])[0]; at = 4
            if len(buf) < at + n: break
            out.append(buf[at:at+n].decode()); buf = buf[at+n:]
        try:
            d = s.recv(65536)
            if not d: break
            buf += d
        except socket.timeout:
            pass
    c[1] = buf
    return out

def send(c, text):
    data = text.encode(); mask = os.urandom(4)
    hdr = bytes([0x81, 0x80 | len(data)])
    c[0].sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

n = 12
clients = [connect(f"c{i}") for i in range(n)]
time.sleep(0.3)
for c in clients: frames(c, time.time() + 0.1)   # welcomes and joins
send(clients[0], "hello from c0")
send(clients[n - 1], "hello from c11")
ok = 0
for i, c in enumerate(clients):
    got = frames(c, time.time() + 0.6)
    if "c0: hello from c0" in got and "c11: hello from c11" in got: ok += 1
    else: print(f"c{i} got {got}")
print(f"{ok}/{n} clients got both messages")
sys.exit(0 if ok == n else 1)

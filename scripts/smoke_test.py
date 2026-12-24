#!/usr/bin/env python3
"""Read-only production smoke tests for the Caller Django + Channels stack.

Checks through the public Nginx endpoint (zero DB writes, zero secrets required):
  1. GET /api/health/ -> HTTP 200 and JSON {"status": "ok", "database": "ok"}
  2. GET /admin/login/ -> HTTP 200
  3. GET /static/admin/css/base.css -> HTTP 200
  4. Real WebSocket upgrade handshake (101 Switching Protocols) on /ws/calls/
     plus JWT auth-rejection check (invalid token closes with code 4401).

Usage:
  python3 backend/scripts/smoke_test.py http://13.63.58.135
  python3 backend/scripts/smoke_test.py https://api.example.com
"""

import base64
import json
import os
import socket
import ssl
import struct
import sys
import urllib.error
import urllib.parse
import urllib.request


WS_PATH = "/ws/calls/"
EXPECTED_WS_AUTH_CLOSE = 4401


def _http_get(url, timeout=15):
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "CallerSmokeTest/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GET {url} returned HTTP {exc.code}: {body[:200]}") from exc


def _ws_send_json(sock, payload):
    raw = json.dumps(payload).encode("utf-8")
    mask = os.urandom(4)
    header = bytearray([0x81])  # FIN + text frame
    length = len(raw)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    header.extend(mask)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(raw))
    sock.sendall(bytes(header) + masked)


def _ws_read_frame(sock, leftover):
    def read_exact(n):
        nonlocal leftover
        while len(leftover) < n:
            chunk = sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket closed unexpectedly before frame completed.")
            leftover += chunk
        out, leftover = leftover[:n], leftover[n:]
        return out

    first = read_exact(2)
    opcode = first[0] & 0x0F
    length = first[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", read_exact(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", read_exact(8))[0]
    data = read_exact(length)
    return opcode, data, leftover


def check_websocket(parsed, timeout=15):
    use_tls = parsed.scheme == "https"
    host = parsed.hostname
    port = parsed.port or (443 if use_tls else 80)
    host_header = host if (use_tls and port == 443) or (not use_tls and port == 80) else f"{host}:{port}"

    raw_sock = socket.create_connection((host, port), timeout=timeout)
    if use_tls:
        ctx = ssl.create_default_context()
        sock = ctx.wrap_socket(raw_sock, server_hostname=host)
    else:
        sock = raw_sock

    try:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {WS_PATH} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(request.encode("ascii"))

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise RuntimeError("Connection closed during WebSocket handshake.")
            buf += chunk
        header_bytes, leftover = buf.split(b"\r\n\r\n", 1)
        status_line = header_bytes.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
        if "101" not in status_line:
            raise RuntimeError(f"Expected HTTP 101 WebSocket upgrade on {WS_PATH}, got: {status_line}")

        # Verify auth middleware rejects an invalid token with close code 4401 (read-only).
        _ws_send_json(sock, {"type": "auth", "token": "smoke-test-invalid-token"})
        opcode, data, _ = _ws_read_frame(sock, leftover)
        if opcode != 8:
            raise RuntimeError(f"Expected WebSocket close frame (opcode 8), got opcode {opcode}.")
        close_code = struct.unpack("!H", data[:2])[0] if len(data) >= 2 else None
        if close_code != EXPECTED_WS_AUTH_CLOSE:
            raise RuntimeError(f"Expected close code {EXPECTED_WS_AUTH_CLOSE}, got {close_code}.")
    finally:
        sock.close()


def main():
    if len(sys.argv) != 2:
        print("Usage: smoke_test.py <base_url>", file=sys.stderr)
        sys.exit(2)

    base_url = sys.argv[1].strip().rstrip("/")
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        print("Invalid base URL: expected http:// or https:// with a valid hostname.", file=sys.stderr)
        sys.exit(2)
    if parsed.username is not None or parsed.password is not None:
        print("Invalid base URL: credentials/userinfo are not allowed.", file=sys.stderr)
        sys.exit(2)
    if parsed.query or parsed.fragment:
        print("Invalid base URL: query parameters and fragments are not allowed.", file=sys.stderr)
        sys.exit(2)
    try:
        _ = parsed.port
    except ValueError:
        print("Invalid base URL: port must be a valid integer.", file=sys.stderr)
        sys.exit(2)

    ws_scheme = "wss" if parsed.scheme == "https" else "ws"
    if parsed.scheme == "http":
        print(
            "NOTE: Running smoke tests over plain HTTP (ws:// for WebSocket). "
            "HTTPS/TLS (wss://) is required for production deployments."
        )
    else:
        print(f"Running smoke tests over HTTPS with TLS verification ({ws_scheme}:// for WebSocket): {parsed.netloc}")

    # 1. Health endpoint + DB connectivity
    status, body = _http_get(f"{base_url}/api/health/")
    if status != 200:
        raise RuntimeError(f"Health endpoint returned HTTP {status}.")
    data = json.loads(body)
    if data.get("status") != "ok" or data.get("database") != "ok":
        raise RuntimeError(f"Unexpected health payload: {data}")
    print(f"[OK] GET {base_url}/api/health/ -> 200 {data}")

    # 2. Django Admin login page
    status, _ = _http_get(f"{base_url}/admin/login/")
    if status != 200:
        raise RuntimeError(f"Admin login returned HTTP {status}.")
    print(f"[OK] GET {base_url}/admin/login/ -> 200")

    # 3. Static file served by Nginx from static_volume
    status, _ = _http_get(f"{base_url}/static/admin/css/base.css")
    if status != 200:
        raise RuntimeError(f"Static file returned HTTP {status}.")
    print(f"[OK] GET {base_url}/static/admin/css/base.css -> 200")

    # 4. WebSocket upgrade handshake + auth enforcement
    check_websocket(parsed)
    ws_scheme = "wss" if parsed.scheme == "https" else "ws"
    print(f"[OK] {ws_scheme}://{parsed.netloc}{WS_PATH} -> 101 Switching Protocols + auth close {EXPECTED_WS_AUTH_CLOSE}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[FAIL] Smoke test failed: {exc}", file=sys.stderr)
        sys.exit(1)

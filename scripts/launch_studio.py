#!/usr/bin/env python3
"""Launch the local-first Photo Content OS Studio in the default browser."""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
from pathlib import Path

SYSTEM_ROOT = Path(__file__).resolve().parent.parent
if str(SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(SYSTEM_ROOT))

from studio.desk.sessions import DeskError, issue_session  # noqa: E402
from studio.logging_setup import configure_logging  # noqa: E402
from studio.server import serve  # noqa: E402

LOGGER = logging.getLogger(__name__)

# Fragments stay out of HTTP request lines, access logs and referrers.
_BOOTSTRAP = b"""<!doctype html><meta charset="utf-8"><script>
const ticket = location.hash.slice(1);
history.replaceState(null, "", location.pathname);
fetch(location.pathname, {method: "POST", referrerPolicy: "same-origin", body: ticket})
  .then(() => location.replace("/"));
</script>"""


def _open_local(link):
    """Dispatch via the desktop shell. Never put a bearer URL in argv."""
    if sys.platform == "win32":
        os.startfile(link)
    elif sys.platform == "darwin":
        # The URL consists solely of the checked loopback origin and a URL-safe ticket.
        try:
            subprocess.run(["/usr/bin/osascript", "-"], input=f'open location "{link}"',
                           text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=True, timeout=5)
        except subprocess.SubprocessError:
            raise RuntimeError("无法打开本机浏览器。") from None
    else:
        raise OSError("当前系统无法安全打开浏览器。")


def _session_handler(base, sessions):
    class SessionHandler(base):
        def _reply(self, status, body=b"", cookie=None):
            self.send_response(status)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "connect-src 'self'; frame-ancestors 'none'")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            if self.path != "/_studio/session":
                return super().do_GET()
            if self.headers.get("Host") != sessions.host:
                return self._reply(403)
            self._reply(200, _BOOTSTRAP)

        def do_POST(self):  # noqa: N802
            if self.path == "/_studio/open":
                self.close_connection = True
                if (self.headers.get("Host") != sessions.host
                        or self.headers.get("Origin") != sessions.origin):
                    return self._reply(403)
                try:
                    sessions.open_browser(_open_local)
                except DeskError as exc:
                    return self._reply(exc.status)
                return self._reply(204)
            if self.path != "/_studio/session":
                return super().do_POST()
            self.close_connection = True
            if (self.headers.get("Host") != sessions.host or self.headers.get("Origin") != sessions.origin
                    or self.headers.get("Content-Length") != "43" or "Transfer-Encoding" in self.headers):
                return self._reply(403)
            try:
                self.connection.settimeout(5)
                cookie = sessions.exchange(self.rfile.read(43).decode("ascii"))
            except (DeskError, UnicodeError, TimeoutError):
                return self._reply(403)
            self._reply(204, cookie=cookie)

    return SessionHandler


def main() -> int:
    configure_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".photo-content-os" / "studio")
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1", "localhost", "::1"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    sessions = None

    def ready(url: str) -> None:
        nonlocal sessions
        sessions = issue_session(args.state_dir, url)
        LOGGER.info("Photo Content OS Studio ready at %s", url)
        print(f"Photo Content OS Studio: {url}")
        print(f"Local state: {args.state_dir}")

    server = serve(state_dir=args.state_dir, host=args.host, port=args.port, on_ready=ready, prepare_caches=True)
    try:
        server.desk_sessions = sessions
        server.RequestHandlerClass = _session_handler(server.RequestHandlerClass, sessions)
        if not args.no_browser:
            try:
                sessions.open_browser(_open_local)
            except DeskError as exc:
                LOGGER.warning("%s", exc)
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nStudio stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

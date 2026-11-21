"""Change notifications for the real-time library and leaderboards.

Every write bumps a version number per channel ("library": quizzes; "boards": scores). Each open
`GET /api/events` stream compares those numbers twice a second and tells its browser which channel
changed, so the browser re-reads only that view. The stream never carries quiz or score data, so it
needs no authorisation and can't leak anything.
"""
import threading

CHANNELS = ("library", "boards")
_lock = threading.Lock()
_versions = dict.fromkeys(CHANNELS, 0)


def bump(*channels: str) -> None:
    with _lock:
        for c in channels:
            _versions[c] += 1


def snapshot() -> dict:
    with _lock:
        return dict(_versions)


def channels_for(method: str, path: str) -> tuple:
    """Which views a successful write changes. Starting an attempt or asking the owner to retry changes neither."""
    if method not in ("POST", "PATCH", "PUT", "DELETE"):
        return ()
    if path.startswith("/api/attempts/"):
        return ("boards",) if path.endswith(("/answers", "/finish")) else ()
    if path.startswith("/api/quizzes"):
        return () if path.endswith(("/attempts", "/retry-requests")) else ("library",)
    return ()


class Connections:
    """Open streams per client IP, so one client can't hold every connection the server has."""

    def __init__(self, per_ip: int):
        self.per_ip, self.open, self.lock = per_ip, {}, threading.Lock()

    def acquire(self, ip: str) -> bool:
        with self.lock:
            if self.open.get(ip, 0) >= self.per_ip:
                return False
            self.open[ip] = self.open.get(ip, 0) + 1
            return True

    def release(self, ip: str) -> None:
        with self.lock:
            self.open[ip] = self.open.get(ip, 1) - 1
            if self.open[ip] <= 0:
                del self.open[ip]


class ChangeNotifier:
    """ASGI middleware: after a write succeeds (status < 400), bump the channels it changed."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        changed = channels_for(scope.get("method", ""), scope.get("path", ""))
        if not changed:
            return await self.app(scope, receive, send)

        async def watch(message):
            if message["type"] == "http.response.start" and message["status"] < 400:
                bump(*changed)
            await send(message)

        await self.app(scope, receive, watch)

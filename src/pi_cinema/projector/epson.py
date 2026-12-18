"""Epson Web Control: ESC/VP21 commands over the projector's HTTP JSON endpoint (SPEC §7.1, #7).

The EB-FH52 has no CEC and no PJLink, and its ESC/VP.net port (3629) refuses the handshake
(all checked on it 2026-12-18). Its web interface takes the same ESC/VP21 commands:
GET /cgi-bin/json_query?jsoncallback=PWR? with digest auth as EPSONWEB. It answers
401 without a Referer from its own control page.
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.parse
import urllib.request

REQUEST_TIMEOUT_S = 5.0
# The reply is a few dozen bytes of JSON; anything far bigger isn't the projector.
MAX_REPLY_BYTES = 64 * 1024
USER = "EPSONWEB"
# What send() returns when the projector rejects or can't answer a command right now
# (every query answers this for ~40 s after power on).
ERR = "ERR"


class ProjectorError(Exception):
    """The projector couldn't be reached or answered something unexpected."""


class WebControl:
    def __init__(self, host: str, password: str, timeout_s: float = REQUEST_TIMEOUT_S) -> None:
        self._base = f"http://{host}"
        passwords = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        passwords.add_password(None, self._base + "/", USER, password)
        self._opener = urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(passwords))
        self._timeout_s = timeout_s
        # One command at a time: the projector's web server is small.
        self._lock = asyncio.Lock()

    def _get(self, command: str) -> str:
        url = f"{self._base}/cgi-bin/json_query?jsoncallback={urllib.parse.quote(command)}"
        headers = {"Referer": f"{self._base}/cgi-bin/webconf", "User-Agent": "pi-cinema"}
        try:
            request = urllib.request.Request(url, headers=headers)
            with self._opener.open(request, timeout=self._timeout_s) as r:
                body = r.read(MAX_REPLY_BYTES + 1)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise ProjectorError("the projector refused the Web Control password") from None
            raise ProjectorError(f"the projector answered HTTP {e.code}") from None
        except (urllib.error.URLError, OSError):
            raise ProjectorError("the projector isn't reachable on the network") from None
        try:
            feature = json.loads(body[:MAX_REPLY_BYTES])["projector"]["feature"]
        except (ValueError, KeyError, TypeError):
            raise ProjectorError(
                "the projector sent an answer that isn't Web Control JSON"
            ) from None
        reply = feature.get("reply") if isinstance(feature, dict) else None
        if not isinstance(reply, str) or feature.get("error") is not False:
            return ERR
        return reply

    async def send(self, command: str) -> str:
        """One ESC/VP21 command (PWR?, PWR ON, SOURCE A0…). Its reply, or ERR."""
        async with self._lock:
            return await asyncio.to_thread(self._get, command)

"""
The phone's live connection: `ws/calls/` (Django Channels).

Protocol (JSON messages):

* The client must send ``{"type": "auth", "token": "<JWT access>"}`` within
  AUTH_TIMEOUT seconds; the token is never put in the URL, so it can't end
  up in server logs. Reply: ``{"type": "auth_ok"}``. A bad, expired or
  disabled account closes the socket with code 4401. ``auth`` may be sent
  again with a refreshed token (same user only).
* ``{"type": "caller_details", "call_id": "<uuid>"}`` → the caller-details
  payload (see calls.serializers.caller_details_payload), or
  ``{"type": "error", "code": "NOT_FOUND"}`` for a call the user can't see.
* ``{"type": "ping"}`` → ``{"type": "pong"}``.

The server also pushes ``caller_details`` when a call is answered
(calls.realtime.push_caller_details). The same data is available over HTTP
at GET /calls/{id}/caller-details/, the fallback when the socket is down.
"""

import asyncio
import time
import uuid

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

from calls import services
from calls.models import CallHistory
from calls.realtime import jsonable, user_group
from calls.serializers import caller_details_payload
from core.permissions import is_admin_or_staff


AUTH_TIMEOUT = 10
CLOSE_UNAUTHORIZED = 4401


@database_sync_to_async
def _authenticate(raw_token):
    """(user, expiry timestamp), or None."""
    auth = JWTAuthentication()
    try:
        token = auth.get_validated_token(raw_token)
        user = auth.get_user(token)  # also refuses disabled accounts
    except (InvalidToken, TokenError, AuthenticationFailed):
        return None
    if not is_admin_or_staff(user):
        return None
    return user, float(token["exp"])


@database_sync_to_async
def _details(user, call_id):
    try:
        call = services.calls_for(user).get(unique_call_id=call_id)
    except (CallHistory.DoesNotExist, ValueError):
        return None
    return jsonable(caller_details_payload(call, services.caller_details_lookup(call)))


class CallConsumer(AsyncJsonWebsocketConsumer):
    user = None
    expires_at = 0.0
    group = None
    auth_timer = None

    async def connect(self):
        await self.accept()
        self.auth_timer = asyncio.ensure_future(self._close_if_not_authenticated())

    async def disconnect(self, code):
        if self.auth_timer:
            self.auth_timer.cancel()
        if self.group:
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def _close_if_not_authenticated(self):
        await asyncio.sleep(AUTH_TIMEOUT)
        if self.user is None:
            await self.close(code=CLOSE_UNAUTHORIZED)

    async def receive_json(self, content, **kwargs):
        kind = content.get("type") if isinstance(content, dict) else None
        if kind == "auth":
            await self._auth(content.get("token"))
        elif kind == "ping":
            await self.send_json({"type": "pong"})
        elif self.user is None:
            await self.close(code=CLOSE_UNAUTHORIZED)
        elif not await self._still_valid():
            return
        elif kind == "caller_details":
            await self._send_details(content.get("call_id"))
        else:
            await self._error("BAD_REQUEST", "Unknown message type.")

    async def _auth(self, raw_token):
        result = await _authenticate(raw_token) if isinstance(raw_token, str) and raw_token else None
        if result is None or (self.user is not None and result[0].pk != self.user.pk):
            await self.close(code=CLOSE_UNAUTHORIZED)
            return
        self.user, self.expires_at = result
        if self.group is None:
            self.group = user_group(self.user.pk)
            await self.channel_layer.group_add(self.group, self.channel_name)
        if self.auth_timer:
            self.auth_timer.cancel()
            self.auth_timer = None
        await self.send_json({"type": "auth_ok"})

    async def _still_valid(self):
        """An expired access token ends the socket; the client refreshes and reconnects."""
        if time.time() < self.expires_at:
            return True
        await self._error("TOKEN_EXPIRED", "The session token has expired.")
        await self.close(code=CLOSE_UNAUTHORIZED)
        return False

    async def _send_details(self, call_id):
        try:
            call_id = str(uuid.UUID(str(call_id)))
        except ValueError:
            await self._error("VALIDATION_ERROR", "call_id must be a UUID.")
            return
        payload = await _details(self.user, call_id)
        if payload is None:
            await self._error("NOT_FOUND", "Call not found.", call_id=call_id)
        else:
            await self.send_json(payload)

    async def _error(self, code, message, **extra):
        await self.send_json({"type": "error", "code": code, "message": message, **extra})

    # Channel-layer handler for calls.realtime.push_caller_details.
    async def caller_details(self, event):
        if self.user is not None and await self._still_valid():
            await self.send_json(event["payload"])

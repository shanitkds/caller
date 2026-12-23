"""Pushes to the phone's WebSocket (see calls/consumers.py)."""

import json
import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from rest_framework.utils.encoders import JSONEncoder

from calls import services
from calls.serializers import caller_details_payload


logger = logging.getLogger(__name__)


def user_group(user_id):
    return f"user_{user_id}"


def jsonable(payload):
    """Dates and decimals as the REST API writes them."""
    return json.loads(json.dumps(payload, cls=JSONEncoder))


def push_caller_details(call):
    """
    Send the caller's details to every socket of the call's staff member.

    Never raises: the push is a speed-up, the phone falls back to
    GET /calls/{id}/caller-details/.
    """
    try:
        layer = get_channel_layer()
        if layer is None:
            return
        payload = jsonable(caller_details_payload(call, services.caller_details_lookup(call)))
        async_to_sync(layer.group_send)(user_group(call.staff_id), {"type": "caller.details", "payload": payload})
    except Exception:  # noqa: BLE001 - e.g. Redis down; the answer itself is saved
        logger.exception("Could not push caller details for call %s", call.unique_call_id)

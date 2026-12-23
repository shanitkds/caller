"""
ASGI entry point: HTTP (Django) and WebSocket (`ws/calls/`, Django Channels).

Served by daphne: `daphne -b 0.0.0.0 -p 8000 config.asgi:application`.
In development `runserver` serves it too (daphne is in INSTALLED_APPS).
"""

import os

from django.core.asgi import get_asgi_application


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Django must be set up before the consumers (and their models) are imported.
django_asgi_app = get_asgi_application()

from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from django.urls import path  # noqa: E402

from calls.consumers import CallConsumer  # noqa: E402


# No origin check: the mobile app sends no Origin header, and the socket is
# authenticated with the JWT in its first message (no cookies).
application = ProtocolTypeRouter(
    {
        "http": django_asgi_app,
        "websocket": URLRouter([path("ws/calls/", CallConsumer.as_asgi())]),
    }
)

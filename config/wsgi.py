"""WSGI config. Warms the station index and gazetteer so the first request is fast."""

import logging
import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

application = get_wsgi_application()

try:
    from routing.services import geocoding, station_index

    geocoding._gazetteer()
    logging.getLogger(__name__).info("Warmed %d fuel stations", len(station_index.get_index()))
except Exception:  # never block startup on warm-up (e.g. before migrations)
    logging.getLogger(__name__).exception("Warm-up skipped")

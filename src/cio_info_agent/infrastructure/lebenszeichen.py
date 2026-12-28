"""Signs of life for an external monitor such as Healthchecks.io.

The monitor raises an alarm when the signs stay away, so it also notices a host
that is switched off. Only the address is called; no content is transmitted.
"""

from __future__ import annotations

import logging

import httpx

LOG = logging.getLogger(__name__)
_TIMEOUT_SEKUNDEN = 10


def melde(url: str, erfolgreich: bool = True) -> bool:
    """Report success or failure; a monitor that is down never disturbs the caller.

    An empty address means that no monitoring is configured.
    """
    if not url:
        return False
    try:
        antwort = httpx.get(url if erfolgreich else f"{url}/fail", timeout=_TIMEOUT_SEKUNDEN)
        antwort.raise_for_status()
    except httpx.HTTPError as exc:
        # The address is a secret and part of the exception message.
        LOG.warning("Sign of life was not accepted: %s", type(exc).__name__)
        return False
    # Healthchecks.io answers an unknown address with status 200 and this text.
    if "not found" in antwort.text:
        LOG.warning("Sign of life was not accepted: the monitor does not know the address")
        return False
    return True

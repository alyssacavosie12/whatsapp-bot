"""WhatsApp Cloud API client helpers."""

from __future__ import annotations

import logging
import time
from typing import Any, Final

import requests

from core.phone_utils import is_valid_phone, mask_phone, normalize_phone
from core.sender_id import is_valid_recipient
from settings import (
    GRAPH_API_VERSION,
    TEAM_NOTIFY_PHONE,
    TEAM_NOTIFY_WEBHOOK_URL,
    WHATSAPP_MAX_RETRIES,
    WHATSAPP_PHONE_NUMBER_ID,
    WHATSAPP_REQUEST_TIMEOUT_SECONDS,
    WHATSAPP_RETRY_BACKOFF_SECONDS,
    WHATSAPP_TOKEN,
)
from webhook.graph_api import summarize_graph_error

logger = logging.getLogger(__name__)

RETRYABLE_WHATSAPP_STATUSES: Final = {429, 500, 502, 503, 504}

GRAPH_API_BASE: Final = "https://graph.facebook.com"

# Versions Meta has formally deprecated. The check is intentionally a static
# allowlist instead of a network call: deploy-time hint, not runtime gate.
# Update this list whenever Meta publishes a new deprecation in the Graph API
# changelog (https://developers.facebook.com/docs/graph-api/changelog).
DEPRECATED_GRAPH_API_VERSIONS: Final[frozenset[str]] = frozenset(
    {
        "v17.0",
        "v18.0",
        "v19.0",
        "v20.0",
        "v21.0",  # deprecated 2026-01-26
        "v22.0",  # deprecated 2026-05-21
    }
)


def whatsapp_messages_url() -> str:
    """Return the Graph API messages endpoint for the configured number.

    The URL is built lazily so monkeypatching `GRAPH_API_VERSION` (in tests)
    or rotating it via the environment takes effect on the next call without
    re-importing the module.
    """
    return f"{GRAPH_API_BASE}/{GRAPH_API_VERSION}/{WHATSAPP_PHONE_NUMBER_ID}/messages"


def warn_if_graph_api_version_deprecated() -> None:
    """Log a warning when GRAPH_API_VERSION matches a Meta-deprecated version.

    Called once at app startup. Keeps deployment honest without making a
    network round-trip every boot.
    """
    if GRAPH_API_VERSION in DEPRECATED_GRAPH_API_VERSIONS:
        logger.warning(
            "Graph API %s is deprecated by Meta; bump GRAPH_API_VERSION "
            "(see developers.facebook.com/docs/graph-api/changelog)",
            GRAPH_API_VERSION,
        )


TEAM_WEBHOOK_TIMEOUT_SECONDS: Final = 5.0


def _notify_team_webhook(message: str) -> bool:
    """POST an alert to the team webhook (Slack/Make/Zapier compatible)."""
    if not TEAM_NOTIFY_WEBHOOK_URL.startswith("https://"):
        logger.error("TEAM_NOTIFY_WEBHOOK_URL must be an https:// URL; alert not sent")
        return False

    try:
        response = requests.post(
            TEAM_NOTIFY_WEBHOOK_URL,
            json={"text": message},
            timeout=TEAM_WEBHOOK_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        logger.error("Team webhook alert failed: %s", exc.__class__.__name__)
        return False

    if response.status_code >= 300:
        logger.error("Team webhook alert failed: status=%s", response.status_code)
        return False

    return True


def notify_team(message: str) -> None:
    """Send an alert to the team WhatsApp number and/or team webhook.

    A lost alert is a lost lead, so every failure is logged at ERROR level:
    WhatsApp only delivers free-form messages to a number that has messaged
    the business in the last 24 hours, which silently drops team alerts
    unless a webhook is configured as well.
    """
    if not TEAM_NOTIFY_PHONE and not TEAM_NOTIFY_WEBHOOK_URL:
        logger.warning(
            "Team alert dropped: set TEAM_NOTIFY_PHONE or TEAM_NOTIFY_WEBHOOK_URL "
            "so handoff requests reach a human"
        )
        return

    if TEAM_NOTIFY_WEBHOOK_URL and _notify_team_webhook(message):
        logger.info("Team notified via webhook")

    if TEAM_NOTIFY_PHONE:
        response = send_whatsapp_message(TEAM_NOTIFY_PHONE, message)
        if response is not None and response.status_code == 200:
            logger.info("Team notified")
        else:
            logger.error(
                "Team WhatsApp alert was NOT delivered (the team phone must have "
                "messaged the bot number within the last 24h)"
            )


def send_whatsapp_message(to_recipient: str, text: str) -> requests.Response | None:
    """Send a text message through the WhatsApp Cloud API with transient retries.

    `to_recipient` may be an E.164 phone number or a Business-Scoped User ID
    (BSUID, post June 2026). Phones are normalized; BSUIDs are passed
    through verbatim. Anything else is rejected before the network call.
    """
    if not WHATSAPP_TOKEN:
        logger.error("WHATSAPP_TOKEN is not set")
        return None

    if not WHATSAPP_PHONE_NUMBER_ID:
        logger.error("WHATSAPP_PHONE_NUMBER_ID is not set")
        return None

    if not to_recipient:
        logger.error("Cannot send message: recipient id is empty")
        return None

    # Normalize phones (52- prefix rule); leave BSUIDs untouched.
    normalized = normalize_phone(to_recipient)
    if normalized and is_valid_phone(normalized):
        to_phone = normalized
    elif is_valid_recipient(to_recipient):
        to_phone = to_recipient
    else:
        logger.error("Cannot send message: recipient id is invalid")
        return None

    url = whatsapp_messages_url()
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "messaging_product": "whatsapp",
        "to": to_phone,
        "type": "text",
        "text": {"body": text},
    }

    max_attempts = max(1, WHATSAPP_MAX_RETRIES)
    last_response: requests.Response | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=WHATSAPP_REQUEST_TIMEOUT_SECONDS,
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            logger.warning(
                "WhatsApp send transient error: attempt=%s error=%s",
                attempt,
                exc.__class__.__name__,
            )
            _sleep_before_retry(attempt, max_attempts)
            continue
        except requests.RequestException as exc:
            logger.error("Failed to send message request: %s", exc.__class__.__name__)
            return None

        last_response = response
        if response.status_code == 200:
            logger.info("Message sent to %s", mask_phone(to_phone))
            return response

        if response.status_code not in RETRYABLE_WHATSAPP_STATUSES:
            logger.error(
                "Failed to send message: status=%s, graph_error=%s",
                response.status_code,
                summarize_graph_error(response),
            )
            return response

        logger.warning(
            "WhatsApp send retry: attempt=%s status=%s",
            attempt,
            response.status_code,
        )
        _sleep_before_retry(attempt, max_attempts)

    logger.error("WhatsApp send exhausted retries for %s", mask_phone(to_phone))
    return last_response


def _sleep_before_retry(attempt: int, max_attempts: int) -> None:
    """Sleep with exponential backoff unless there are no attempts left."""
    if attempt >= max_attempts:
        return

    time.sleep(WHATSAPP_RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1)))

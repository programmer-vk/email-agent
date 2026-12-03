"""Gmail API service for one user, built from their stored (encrypted) token."""

import json
import random
import threading
import time

from agent.gmail.normalize import Fetcher
from agent.gmail.parse import AttachmentInfo, decode_b64
from agent.models import GmailToken
from agent.security import hash_token
from agent.services.gmail_oauth import credentials_for

MAX_ATTEMPTS = 7  # backoff 1+2+4+8+16+32 s ≈ 1 min: outlasts Gmail's per-user per-minute quota window
RATE_LIMIT_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "backendError"}


class GmailAuthError(Exception):
    """Gmail can't be used for this user (not connected / expired). Message is UI-safe."""


# One Credentials object per user+token, so the short-lived access token is reused
# instead of asking Google for a new one on every API call.
_creds_cache: dict[tuple[int, str], object] = {}
_creds_lock = threading.Lock()


def build_service(token: GmailToken):
    from googleapiclient.discovery import build

    from agent import demo

    if demo.is_demo_user(token.user_id):  # public demo: in-memory fictional inbox, never Google
        return demo.mailbox(token)

    key = (token.user_id, hash_token(token.encrypted_refresh_token))
    with _creds_lock:
        creds = _creds_cache.get(key)
        if creds is None:
            creds = credentials_for(token)
            _creds_cache[key] = creds
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _error_reason(exc) -> str:
    try:
        errors = json.loads(exc.content).get("error", {}).get("errors") or []
        return errors[0].get("reason", "") if errors else ""
    except Exception:
        return ""


def execute(request):
    """Run a Gmail API request, retrying rate limits and server errors with backoff."""
    from googleapiclient.errors import HttpError

    delay = 1.0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return request.execute(num_retries=0)
        except HttpError as exc:
            status, reason = exc.resp.status, _error_reason(exc)
            retryable = status in (429, 500, 502, 503, 504) or (status == 403 and reason in RATE_LIMIT_REASONS)
            if not retryable or attempt == MAX_ATTEMPTS:
                raise
            time.sleep(delay + random.uniform(0, 0.5))
            delay = min(delay * 2, 32)


def make_fetcher(service) -> Fetcher:
    def fetch(message_id: str, info: AttachmentInfo) -> bytes | None:
        if not info.attachment_id:
            return None
        resp = execute(
            service.users().messages().attachments().get(userId="me", messageId=message_id, id=info.attachment_id)
        )
        return decode_b64(resp["data"])

    return fetch

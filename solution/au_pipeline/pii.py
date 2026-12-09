"""PII protection.

We never store a PII value. The phone is the join key between leads and
events, so we keep only:

* ``phone_hash``: HMAC-SHA256(key, canonical phone). It is keyed, so it
  cannot be reversed with a lookup table of the ~4 billion Indian mobile
  numbers unless someone also has the key.
* ``phone_last4``: the last four digits, which the report shows anyway
  (``+91******1234``).

Other PII fields (for example the customer's name) are only checked for
presence and then thrown away.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import sys

ENV_KEY = "AU_PII_KEY"
_DEV_KEY = "dev-only-insecure-key-change-me"
_warned = False


def get_key() -> bytes:
    global _warned
    key = os.environ.get(ENV_KEY)
    if not key:
        if not _warned:
            print(f"warning: {ENV_KEY} not set, using the insecure development key", file=sys.stderr)
            _warned = True
        key = _DEV_KEY
    return key.encode("utf-8")


def key_fingerprint(key: bytes) -> str:
    """Stored in the DB so a run with a different key fails loudly instead of
    silently turning every event into an orphan."""
    return hmac.new(key, b"au-pipeline-key-check", hashlib.sha256).hexdigest()[:16]


def phone_hash(canonical_phone: str, key: bytes) -> str:
    return hmac.new(key, canonical_phone.encode("utf-8"), hashlib.sha256).hexdigest()


def mask_last4(last4: str) -> str:
    return f"+91******{last4}"

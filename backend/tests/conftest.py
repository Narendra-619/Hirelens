"""Test-suite configuration.

Signup OTPs are persisted to Supabase in production. The suite must not reach
the network for that, so it pins the in-memory store — the same fallback code
path used when ``signup_otps`` is not deployed. Tests that cover the database
store opt back in explicitly by patching the backend mode.
"""

import os

os.environ.setdefault("OTP_STORE_BACKEND", "memory")

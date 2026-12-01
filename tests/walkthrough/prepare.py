"""Generate ephemeral Supabase Auth signing material for the browser test stack."""

import json
import secrets
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm

key = json.loads(ECAlgorithm.to_jwk(ec.generate_private_key(ec.SECP256R1())))
key.update(kid=str(uuid4()), alg="ES256", use="sig", key_ops=["sign", "verify"])
Path(".tmp/browser/auth.env").write_text(
    f"GOTRUE_JWT_KEYS={json.dumps([key])}\n"
    f"GOTRUE_JWT_SECRET={secrets.token_urlsafe(48)}\n"
)

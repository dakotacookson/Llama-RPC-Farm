"""Minimal farm for the sync E2E: the real sync router over real HTTPS.

argv: <workdir> <port>. Reuses <workdir>/cert.pem across restarts (so the
pinned fingerprint stays valid) and exposes /debug/chats to read and write
the calling user's chats like the farm UI would.
"""
import datetime
import hashlib
import os
import sys

W, PORT = sys.argv[1], int(sys.argv[2])
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for sub in ("data", "addons", "vk"):
    os.makedirs(os.path.join(W, sub), exist_ok=True)
os.environ.update(LLAMA_FARM_DATA_DIR=W + "/data", FARM_ADDONS_CONFIG_DIR=W + "/addons",
                  FARM_VAULT_KEY_DIR=W + "/vk")
os.environ.pop("FARM_MODE", None)
sys.path.insert(0, os.path.join(ROOT, "src"))

if not os.path.exists(W + "/cert.pem"):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    k = ec.generate_private_key(ec.SECP256R1())
    n = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "e2e-farm")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(n).issuer_name(n)
            .public_key(k.public_key()).serial_number(1).not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=1)).sign(k, hashes.SHA256()))
    with open(W + "/key.pem", "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
    with open(W + "/pin.txt", "w") as f:
        f.write(hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest())
    with open(W + "/cert.pem", "wb") as f:  # last: marks the cert complete
        f.write(cert.public_bytes(serialization.Encoding.PEM))

import uvicorn  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402

from routes import assistant as A  # noqa: E402
from routes import sync_api  # noqa: E402

app = FastAPI()
app.include_router(sync_api.router)


@app.get("/debug/chats")
def chats(request: Request):
    d = A._read_store(A._owner(request), A._store_key(request))
    return {c["id"]: c["messages"][-1]["content"] if c["messages"] else ""
            for c in d.get("conversations") or []}


@app.post("/debug/chats/{cid}")
async def save(cid: str, request: Request):
    body = await request.json()
    A._save_chat(A._owner(request), cid, body["messages"], key=A._store_key(request))
    return {"ok": True}


@app.delete("/debug/chats/{cid}")
def delete(cid: str, request: Request):
    return {"ok": A._delete_chat(A._owner(request), cid, A._store_key(request))}


uvicorn.run(app, host="127.0.0.1", port=PORT, ssl_certfile=W + "/cert.pem",
            ssl_keyfile=W + "/key.pem", log_level="warning")

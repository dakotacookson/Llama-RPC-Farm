"""Memory addendum to SPEC-COMPANION-STANDALONE-MODE-001 sync: Obsidian
notes, Qdrant documents (re-embedded per side), the brain's Qdrant index,
and card attachments (blobs).

Both sides run in one process: ``local`` is a standalone profile, ``farm``
serves rounds via sync_core.serve. Each side has its own data dir, addon
config, Obsidian vault and an in-memory fake Qdrant; embeddings are fake
vectors whose size depends on the model, so a side that uses a different
model really gets a different index."""
import hashlib
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import sync_core  # noqa: E402

DIMS = {"farm-embed": 8, "local-mini": 4, "other-embed": 6}


class FakeQdrant:
    def __init__(self):
        self.cols = {}   # name -> {"dim": int, "points": {id: payload}}
        self.up = True

    def request(self, method, path, body=None, timeout=20, track=True):
        if not self.up:
            return 0, {"error": "down"}
        parts = [p for p in path.split("?")[0].split("/") if p]
        if parts == ["collections"]:
            return 200, {"result": {"collections": [{"name": n} for n in self.cols]}}
        name = parts[1]
        col = self.cols.get(name)
        if len(parts) == 2:
            if method == "GET":
                if not col:
                    return 404, {}
                return 200, {"result": {"config": {"params": {"vectors": {
                    "size": col["dim"]}}}}}
            if method == "PUT":
                self.cols[name] = {"dim": body["vectors"]["size"], "points": {}}
                return 200, {"result": True}
            if method == "DELETE":
                self.cols.pop(name, None)
                return 200, {"result": True}
        if col is None:
            return 404, {}
        tail = parts[2:]
        if tail == ["index"]:
            return 200, {}
        if tail == ["points"] and method == "PUT":
            for p in body["points"]:
                assert len(p["vector"]) == col["dim"], "vector size mismatch"
                col["points"][str(p["id"])] = p["payload"]
            return 200, {}
        if tail == ["points", "delete"]:
            if "points" in body:
                for pid in body["points"]:
                    col["points"].pop(str(pid), None)
            else:
                conds = body["filter"].get("must") or body["filter"].get("should")
                for cond in conds:
                    for pid in [i for i, pl in col["points"].items()
                                if pl.get(cond["key"]) == cond["match"]["value"]]:
                        col["points"].pop(pid)
            return 200, {}
        if tail == ["points", "scroll"]:
            pts = [{"id": i, "payload": pl} for i, pl in col["points"].items()]
            f = (body.get("filter") or {}).get("must")
            if f:
                pts = [p for p in pts if all(
                    p["payload"].get(c["key"]) == c["match"]["value"] for c in f)]
            return 200, {"result": {"points": pts, "next_page_offset": None}}
        raise AssertionError(f"unhandled fake qdrant call {method} {path}")

    def docs(self, name):
        return sorted({pl["doc_id"] for pl in self.cols.get(name, {"points": {}})
                       ["points"].values()})


@pytest.fixture
def env(monkeypatch, tmp_path):
    saved = {k: os.environ.get(k) for k in (
        "FARM_MODE", "FARM_MEMORY_DIR", "LLAMA_FARM_DATA_DIR",
        "FARM_ADDONS_CONFIG_DIR")}
    monkeypatch.delenv("FARM_MODE", raising=False)
    monkeypatch.delenv("FARM_MEMORY_DIR", raising=False)
    monkeypatch.setenv("FARM_MEMORY_REINDEX", "0")  # tests drive run_once
    dirs, qd = {}, {}
    for side in ("local", "farm"):
        (tmp_path / side / "data").mkdir(parents=True)
        (tmp_path / side / "addons").mkdir()
        dirs[side] = (str(tmp_path / side / "data"), str(tmp_path / side / "addons"))
        qd[dirs[side][1]] = FakeQdrant()
    (tmp_path / "farm" / "vault").mkdir()

    def use(side):
        os.environ["LLAMA_FARM_DATA_DIR"], os.environ["FARM_ADDONS_CONFIG_DIR"] = dirs[side]
        if side == "local":
            os.environ["FARM_MODE"] = "standalone"
        else:
            os.environ.pop("FARM_MODE", None)

    use("local")
    from farm_addons import config, ingest, obsidian, qdrant

    def cur():
        return qd[os.environ["FARM_ADDONS_CONFIG_DIR"]]
    monkeypatch.setattr(qdrant, "request", lambda *a, **k: cur().request(*a, **k))

    async def embed(model, texts, batch=32):
        n = DIMS.get(model)
        if not n:
            raise RuntimeError(f"model {model} is not served here")
        return [[(hash((t, i)) % 97) / 97.0 + 0.01 for i in range(n)] for t in texts]
    monkeypatch.setattr(ingest, "embed_texts", embed)

    def on(side, fn, *a, **k):
        use(side)
        try:
            return fn(*a, **k)
        finally:
            use("local")

    def set_model(m):
        data = config.load()
        data.setdefault("rag", {})["sync_embedding_model"] = m
        config.save(data)
    set_model("local-mini")
    on("farm", set_model, "farm-embed")
    on("farm", obsidian.save_settings, {"vault_dir": str(tmp_path / "farm" / "vault")})

    from routes import assistant as A
    farm = sync_core.Ident("farmowner000001", "farm-user-key", login="dana",
                           qallow=None, admin=False)
    local = sync_core.Ident("localowner00001", "local-profile-key")

    class Blobs:  # in-process stand-in for the farm's blob endpoints
        @staticmethod
        def has(sha):
            return bool(on("farm", sync_core.blob_file, farm, sha))

        @staticmethod
        def put(sha, path):
            data = open(path, "rb").read()
            on("farm", sync_core.stage_blob, farm, sha, [data])

        @staticmethod
        def get(sha):
            p = on("farm", sync_core.blob_file, farm, sha)
            return [open(p, "rb").read()]

    net = {"up": True}

    def post(body):
        if not net["up"]:
            raise OSError("offline")
        body = json.loads(json.dumps(body))
        return json.loads(json.dumps(on("farm", sync_core.serve, farm, body)))

    def sync():
        return sync_core.run_client(local, post, blobs=Blobs)

    class W:
        pass
    w = W()
    w.A, w.farm, w.local, w.sync, w.on, w.net, w.tmp = A, farm, local, sync, on, net, tmp_path
    w.q_local, w.q_farm = qd[dirs["local"][1]], qd[dirs["farm"][1]]
    w.vault_local = os.path.join(dirs["local"][0], "vault")
    w.vault_farm = str(tmp_path / "farm" / "vault")
    w.use = use
    yield w
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def _notes(vault, owner):
    root = os.path.join(vault, "Memory", owner)
    out = {}
    for dp, _d, files in os.walk(root):
        for f in files:
            p = os.path.join(dp, f)
            out[os.path.relpath(p, root).replace(os.sep, "/")] = open(p).read()
    return out


def _reindex(w, side):
    import memory_reindex
    return w.on(side, memory_reindex.run_once) if side == "farm" else memory_reindex.run_once()


# ------------------------------------------------------------------ notes

def test_obsidian_memory_notes_sync_both_ways(env):
    w = env
    from farm_addons import memory_router as mr
    got = mr.save_note(w.local.owner, "Trip plan", "Pack the tent")
    assert got["path"].startswith("Memory/" + w.local.owner)
    assert os.path.isdir(w.vault_local), "a local Harness always has a vault"
    w.sync()
    farm_notes = _notes(w.vault_farm, w.farm.owner)
    rel = got["path"].split("/", 2)[2]
    assert "Pack the tent" in farm_notes[rel]

    # a newer edit on the farm comes down; the farm can search it offline
    time.sleep(0.02)
    p = os.path.join(w.vault_farm, "Memory", w.farm.owner, rel)
    with open(p, "a") as f:
        f.write("\nAnd the stove\n")
    w.sync()
    assert "And the stove" in _notes(w.vault_local, w.local.owner)[rel]
    hits = mr.search_notes(w.local.owner, "stove tent")
    assert hits and "stove" in hits[0]["text"]

    # an offline delete reaches the farm on reconnect
    w.net["up"] = False
    os.remove(os.path.join(w.vault_local, "Memory", w.local.owner, rel))
    with pytest.raises(OSError):
        w.sync()
    w.net["up"] = True
    w.sync()
    assert rel not in _notes(w.vault_farm, w.farm.owner)


def test_daily_episode_mirrors_are_regenerated_not_synced(env):
    w = env
    root = os.path.join(w.vault_local, "Memory", w.local.owner)
    os.makedirs(root, exist_ok=True)
    open(os.path.join(root, "2026-12-06.md"), "w").write("# derived mirror\n")
    open(os.path.join(root, "ideas.md"), "w").write("real note\n")
    w.sync()
    assert set(_notes(w.vault_farm, w.farm.owner)) == {"ideas.md"}


def test_a_farm_without_a_vault_never_deletes_local_notes(env):
    w = env
    from farm_addons import obsidian
    w.on("farm", obsidian.save_settings, {"vault_dir": str(w.tmp / "missing")})
    root = os.path.join(w.vault_local, "Memory", w.local.owner)
    os.makedirs(root, exist_ok=True)
    open(os.path.join(root, "keep.md"), "w").write("mine\n")
    st = w.sync()
    assert "vault" in st["waiting"]["notes"]
    assert os.path.exists(os.path.join(root, "keep.md"))
    assert any(c["k"] == "notes/keep.md" for c in sync_core.outbox(w.local))
    # the vault comes back: the note goes up
    w.on("farm", obsidian.save_settings, {"vault_dir": w.vault_farm})
    w.sync()
    assert "keep.md" in _notes(w.vault_farm, w.farm.owner)


# ------------------------------------------------------------------ qdrant docs

def _ingest(name, label, text, model):
    import asyncio
    from farm_addons import ingest
    return asyncio.run(ingest.ingest(name, model, [
        {"type": "text", "text": text, "label": label}], chunk_size=200, overlap=20))


def test_local_documents_go_up_and_are_reembedded_with_the_farm_model(env):
    w = env
    res = _ingest("trips", "packing.md", "# Packing\nTent, stove, map. " * 20,
                  "local-mini")
    doc = res["documents"][0]["doc_id"]
    assert w.q_local.docs("trips") == [doc]
    w.sync()
    from farm_addons import rag_docs
    c = w.on("farm", rag_docs.coll, "dana-trips")
    assert c and c["owner"] == w.farm.owner and c["wire"] == "~trips"
    _reindex(w, "farm")   # a background pass may have done it first
    assert w.q_farm.docs("dana-trips") == [doc]
    assert w.q_farm.cols["dana-trips"]["dim"] == DIMS["farm-embed"]
    # second pass has nothing to do
    assert _reindex(w, "farm")["indexed"] == 0


def test_shared_farm_collections_come_down_and_index_locally_offline(env):
    w = env
    w.on("farm", _ingest, "handbook", "vpn.md", "# VPN\nUse WireGuard. " * 30,
         "farm-embed")
    w.sync()
    from farm_addons import rag_docs
    assert rag_docs.coll("handbook")["wire"] == "handbook"
    # Qdrant is down locally: nothing is lost, it indexes when it is back
    w.q_local.up = False
    assert _reindex(w, "local")["qdrant"] is False
    w.q_local.up = True
    # the background pass (woken by the sync) may index it first: assert the
    # outcome, not which pass did the work
    _reindex(w, "local")
    assert w.q_local.docs("handbook"), "indexed locally once Qdrant is back"
    assert w.q_local.cols["handbook"]["dim"] == DIMS["local-mini"]
    # a farm-side delete removes the local vectors too
    doc = w.q_local.docs("handbook")[0]
    w.on("farm", rag_docs.delete, "handbook", doc)
    w.sync()
    _reindex(w, "local")
    assert "handbook" not in w.q_local.cols, "an emptied mirror is dropped"


def test_users_cannot_write_shared_farm_collections_from_a_laptop(env):
    w = env
    w.on("farm", _ingest, "handbook", "vpn.md", "# VPN\nUse WireGuard. " * 30,
         "farm-embed")
    w.sync()
    from farm_addons import rag_docs
    doc = rag_docs.rows("handbook")[0]["doc_id"]
    time.sleep(0.02)
    rag_docs.put("handbook", doc, {"title": "VPN", "source": "vpn.md",
                                   "text": "laptop rewrite", "chunk_size": 200,
                                   "overlap": 20}, time.time())
    st = w.sync()
    assert st["pushed"] == 0 and st["conflicts"] == 1
    assert "laptop rewrite" not in w.on("farm", rag_docs.text_of, "handbook", doc)
    # the mirror is back to the farm copy; the laptop edit is kept
    assert "WireGuard" in rag_docs.text_of("handbook", doc)
    lost = sync_core.conflicts(w.local)
    assert lost[0]["data"]["text"] == "laptop rewrite"
    assert w.sync()["pushed"] == 0 and sync_core.outbox(w.local) == []


def test_ungranted_shared_collections_stay_on_the_farm(env):
    w = env
    w.on("farm", _ingest, "secret-hr", "pay.md", "# Pay\nbands " * 30, "farm-embed")
    w.farm.qallow = ["handbook"]
    w.sync()
    from farm_addons import rag_docs
    assert rag_docs.coll("secret-hr") is None


def test_a_model_change_rebuilds_a_local_collection(env):
    w = env
    _ingest("notes", "a.md", "# A\nalpha " * 40, "other-embed")
    from farm_addons import config, rag_docs
    assert w.q_local.cols["notes"]["dim"] == DIMS["other-embed"]
    # the provider that served other-embed is gone on this laptop
    rag_docs.put("notes", "newdoc", {"title": "B", "source": "b.md",
                                     "text": "# B\nbeta " * 40, "chunk_size": 200,
                                     "overlap": 20}, time.time())
    import memory_reindex

    async def no_other(model, texts, batch=32):
        if model == "other-embed":
            raise RuntimeError("gone")
        return [[0.5] * DIMS[model] for _ in texts]
    from farm_addons import ingest
    old = ingest.embed_texts
    ingest.embed_texts = no_other
    try:
        memory_reindex.run_once()
    finally:
        ingest.embed_texts = old
    assert w.q_local.cols["notes"]["dim"] == DIMS["local-mini"]
    assert sorted(w.q_local.docs("notes")) == sorted(
        r["doc_id"] for r in rag_docs.rows("notes"))
    assert config.rag_collection_meta()["notes"]["model"] == "local-mini"


# ------------------------------------------------------------------ brain index

def test_brain_qdrant_index_follows_synced_memory(env):
    w = env
    from farm_addons import memory_backends, memory_brain as mb
    import memory_reindex
    mb.remember(w.local.owner, scope="private:" + w.local.owner, kind="fact",
                text="I keep bees", origin="owner", session="interactive")
    w.A._save_settings(w.local.owner, {"embedding_model": "local-mini"}, w.local.key)
    memory_reindex.kick(w.local)
    out = memory_reindex.run_once()
    coll = memory_backends.default_collection(w.local.owner)
    assert out["brain"][w.local.owner]["synced"] == 1
    assert len(w.q_local.cols[coll]["points"]) == 1
    memory_reindex.kick(w.local)
    assert memory_reindex.run_once()["brain"][w.local.owner] == {"skipped": "unchanged"}
    # a memory made on the farm arrives: sync kicks a re-index
    w.on("farm", mb.remember, w.farm.owner, scope="private:" + w.farm.owner,
         kind="fact", text="The farm has a new GPU", origin="owner",
         session="interactive")
    w.sync()
    memory_reindex.run_once()
    assert len(w.q_local.cols[coll]["points"]) == 2
    # the farm's embedding model setting stays on the farm
    s = w.on("farm", w.A._load_settings, w.farm.owner, w.farm.key)
    assert "embedding_model" not in s


# ------------------------------------------------------------------ attachments

def test_card_attachments_sync_as_blobs(env):
    w = env
    import assistant_board as B
    B.ensure_board(w.local.owner, "b1", "Laptop board")
    card = B.create_card(w.local.owner, "b1", "Report")
    payload = os.urandom(200_000)
    att = B.add_attachment(w.local.owner, card["id"], "data.bin", payload,
                           "application/octet-stream")
    w.sync()
    rec, path = w.on("farm", B.attachment_path, w.farm.owner, att["id"])
    assert rec and open(path, "rb").read() == payload
    # farm-side attachment comes down
    data2 = b"farm notes " * 1000
    att2 = w.on("farm", B.add_attachment, w.farm.owner, card["id"], "n.txt", data2)
    w.sync()
    rec2, p2 = B.attachment_path(w.local.owner, att2["id"])
    assert open(p2, "rb").read() == data2
    # deletes propagate and remove the file
    B.delete_attachment(w.local.owner, att["id"])
    w.sync()
    assert w.on("farm", B.attachment_path, w.farm.owner, att["id"]) == (None, None)
    assert not os.path.exists(path)
    assert w.sync() == {"pushed": 0, "pulled": 0, "conflicts": 0, "rounds": 1}


def test_a_record_without_its_blob_is_refused_not_lost(env):
    w = env
    import assistant_board as B
    B.ensure_board(w.local.owner, "b1", "Laptop board")
    card = B.create_card(w.local.owner, "b1", "Report")
    att = B.add_attachment(w.local.owner, card["id"], "x.txt", b"hello")
    w.sync()  # card + attachment arrive together
    ch = [c for c in sync_core.outbox(w.local)]
    assert ch == []
    sha = hashlib.sha256(b"hello").hexdigest()
    body = {"v": 1, "device": "x", "cursor": 9e18, "now": time.time(),
            "changes": [{"k": "boards/attachment/zzz", "u": time.time(), "h": "h",
                         "del": False, "data": {"card_id": card["id"],
                                                "filename": "y", "_blob": "0" * 64}}]}
    resp = w.on("farm", sync_core.serve, w.farm, body)
    assert resp["acks"][0] == {"k": "boards/attachment/zzz", "ok": False,
                               "error": "blob missing"}
    assert sha and att

"""Git-guarded codebase indexing and Qdrant code search."""
import asyncio
import subprocess

from farm_addons import memory_code as mc


def _git_repo(path):
    def run(*args):
        return subprocess.run(["git", "-C", str(path), *args],
                              capture_output=True, text=True, check=True)
    run("init")
    run("config", "user.email", "test@example.com")
    run("config", "user.name", "Test")
    (path / "app.py").write_text("def hello():\n    return 'world'\n",
                                 encoding="utf-8")
    (path / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
    (path / "README.md").write_text("# Demo\n", encoding="utf-8")
    (path / "secret_token.py").write_text("TOKEN='x'\n", encoding="utf-8")
    run("add", ".")
    run("commit", "-m", "init")


def test_index_codebase_git_guard_and_secret_filter(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_repo(repo)
    monkeypatch.setattr(mc, "_state_path",
                        lambda: str(tmp_path / "code_index.json"))
    seen = {}

    async def fake_ingest(collection, model, sources, **kwargs):
        seen["collection"] = collection
        seen["sources"] = [x["path"] for x in sources]
        return {"chunks": 2, "collection": collection}

    monkeypatch.setattr(mc.ingest, "ingest", fake_ingest)
    res = asyncio.run(mc.index_codebase(
        "o", str(repo), model="nomic", limit=20))
    assert res["code_index"]["collection"] == seen["collection"]
    names = [x.rsplit("/", 1)[-1] for x in seen["sources"]]
    assert "app.py" in names
    assert "README.md" not in names  # code-only index: docs and config are left out
    assert ".env" not in names
    assert "secret_token.py" not in names
    assert mc.active("o")["commit"]


def test_index_codebase_rejects_non_git(tmp_path):
    try:
        asyncio.run(mc.index_codebase("o", str(tmp_path), model="nomic"))
    except ValueError as e:
        assert "git" in str(e).lower()
    else:
        raise AssertionError("non-git workspace was accepted")


def test_search_code_uses_registered_collection(monkeypatch, tmp_path):
    monkeypatch.setattr(mc, "active", lambda owner: {
        "collection": "code-x", "model": "nomic", "commit": "abc",
        "workspace": "/repo"})

    async def fake_embed(model, texts, **_kw):
        return [[0.1, 0.2]]

    def fake_request(method, path, body):
        return 200, {"result": [{
            "id": "p1", "score": 0.9,
            "payload": {"text": "def hello(): pass", "source": "app.py",
                        "doc_id": "p1"}}]}

    monkeypatch.setattr(mc.ingest, "embed_texts", fake_embed)
    monkeypatch.setattr(mc.qdrant, "request", fake_request)
    hits = asyncio.run(mc.search_code("o", "hello", k=2))
    assert hits and hits[0]["source"] == "code:app.py"
    assert hits[0]["commit"] == "abc"

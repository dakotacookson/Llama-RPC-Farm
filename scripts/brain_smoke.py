#!/usr/bin/env python3
"""One-command brain smoke test: graph/as-of, scopes, rerank, extraction, eval.

Uses a throw-away memory dir; no model, no network. Exits non-zero on failure.
"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
os.environ["FARM_MEMORY_DIR"] = tempfile.mkdtemp(prefix="brain-smoke-")

from farm_addons import memory_brain as mb  # noqa: E402
from farm_addons import memory_extract as ex  # noqa: E402
from farm_addons import rerank  # noqa: E402
import memory_eval  # noqa: E402

FAIL = []


def check(name, condition, detail=""):
    ok = bool(condition)
    print(("PASS " if ok else "FAIL ") + name + ((" — " + detail) if detail else ""))
    if not ok:
        FAIL.append(name)


now = time.time()

# 1. temporal graph / as-of / supersede
mb.remember("smoke", scope="org:smoke", kind="fact",
            text="the vault is on nas", origin="owner",
            subject="vault", predicate="is_on", object="nas",
            valid_from=now - 100, source="s1")
mb.remember("smoke", scope="org:smoke", kind="fact",
            text="the vault is on synology", origin="owner",
            subject="vault", predicate="is_on", object="synology",
            valid_from=now - 50, source="s2")
before = [x["object"] for x in mb.graph_recall(
    "smoke", query="vault", scopes=["org:smoke"], as_of=now - 75)]
after = [x["object"] for x in mb.graph_recall(
    "smoke", query="vault", scopes=["org:smoke"], as_of=now)]
check("temporal as-of before update", before == ["nas"], str(before))
check("temporal supersede now", after == ["synology"], str(after))
stats = mb.stats("smoke")
check("graph entities/edges", stats["entities"] >= 3 and stats["edges"] >= 2,
      str(stats))

# 2. board/run scopes are reachable with wildcards
mb.remember("smoke", scope="board:b1", kind="episode",
            text="agent report: the gateway runs on 8090", origin="agent",
            session="run", source="s3", created=now - 10, unique=True)
mb.remember("smoke", scope="run:r1", kind="note",
            text="bus: deploy the gateway", origin="agent", session="run",
            created=now - 9)
hits = mb.recall("smoke", scopes=["board:*", "run:*"], query="gateway",
                 k=5, now=now + 1)
check("board/run wildcard recall", len(hits) >= 1, str(len(hits)))

# 3. reranker
r = rerank.rerank("where is the vault on nas",
                  ["unrelated note", "the vault is on nas"])
check("reranker orders the relevant first", r["order"][0] == 1,
      r.get("method", ""))

# 4. extraction with a fake completion
mb.remember("smoke", scope="board:b2", kind="episode",
            text="the database is on dbhost", origin="agent",
            session="run", source="s4", created=now - 5, unique=True)


def fake(prompt):
    return json.dumps({"facts": [{
        "statement": "the database is on dbhost", "subject": "database",
        "predicate": "is_on", "object": "dbhost", "confidence": 0.9,
        "evidence": 1}]})


out = ex.extract("smoke", completion=fake, force=True)
check("extraction wrote a fact", out.get("facts") == 1, str(out))
extracted = mb.graph_recall("smoke", query="database", scopes=["org:smoke"],
                            as_of=now + 10)
check("extracted fact is in the graph",
      any(x.get("object") == "dbhost" for x in extracted))

# 5. eval harness dry run
cases = [{
    "id": "smoke-case", "scope": "eval:smoke",
    "episodes": [{"text": "the vault is on nas", "created": now - 20,
                  "source": "s9"}],
    "questions": [{"id": "q1", "question": "where is the vault?",
                   "answer": "nas", "type": "single",
                   "evidence": ["s9"], "now": now + 1}],
}]
result = memory_eval.run_eval(cases, k=4)
check("eval recall", result["summary"]["recall_at_k"] == 1.0,
      str(result["summary"]))

print()
if FAIL:
    print("FAILED:", ", ".join(FAIL))
    sys.exit(1)
print("ALL BRAIN SMOKE CHECKS PASSED")

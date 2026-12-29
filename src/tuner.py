"""Model auto-tune: math-first estimate, live-verify after.

Flow: download -> configure (hardware selected in form is REQUIRED:
servers + device_order chips) -> safe defaults -> Tune -> save winner.

Phase 1 (0 loads, pure math): weights + mmproj + KV(ctx) + SSM state +
MTP draft overhead vs usable VRAM -> max ctx + integer split weights +
safe ubatch. Mirrors Ollama fit-vram logic.

Phase 2 (staged live search, early exits): baseline at the user's ctx,
then MTP variants, KV ladder, forced splits, ctx balance walk,
ubatch/batch/margin neighbors, MoE expert placement + cache, threads
for CPU-bound models, flash/SWA fallbacks. Each stage composes from the
current SAFE winner so earlier wins are never reverted.
Winner saved. ctx-size is NEVER changed: it is the user's.
"""
import os
import re
import time
import threading
import urllib.request
import json as _json

import config_loader as cfg
import gguf_inspect
import path_resolver
import stats_collector
import agent_client
from runtime_paths import data_dir
from safe_paths import under


def _generated_dir():
    """Writable generated/ dir in the per-user data root (never the
    PyInstaller bundle, which is a throwaway extraction directory)."""
    d = os.path.join(data_dir(), "generated")
    os.makedirs(d, exist_ok=True)
    return d


def _generated_path(name):
    return os.path.join(_generated_dir(), name)

# ctx ladder we walk DOWN from the math estimate until tok/s >= target
CTX_LADDER = [262144, 200000, 160000, 128000, 100000,
              65536, 49152, 32768, 16384, 8192, 4096]
UBATCH_CANDIDATES = [256, 320, 376, 448, 512]
# MoE expert-cache ladders. These flags only matter when expert weights
# live on the CPU (--cpu-moe / --n-cpu-moe): --moe-cache-mib sizes the
# GPU-side hot-expert cache and --moe-cache-cpu-share picks whether cache
# misses are CPU-computed or uploaded. GPU-resident MoE has no host
# experts, so stage 5c must NOT probe them there (pure noise).
MOE_CACHE_MIB_CANDIDATES = [2048, 4096, 8192, 12288]
MOE_CACHE_CPU_SHARE_CANDIDATES = [0.0, 0.5, 1.0]
# Single source of truth for first-load batch sizes (safe_defaults,
# estimate, and the per-trial fallback all use these).
DEFAULT_BATCH = 1024
DEFAULT_UBATCH = 1024
TARGET_TPS_RPC = 20.0    # multi-box over ~1GbE: the physics band
TARGET_TPS_LOCAL = 25.0  # single box, no network hops: aim higher
TARGET_TPS_DEFAULT = TARGET_TPS_RPC
HEADROOM_FRac = 0.90  # keep 10% VRAM free (fragmentation + server overhead)
RAM_USABLE_FRAC = 0.80  # never plan against all system RAM (matches placement)
SLOW_GPU_DERATE = {  # memory-bandwidth / arch derate for split weighting
    "GTX 1080": 0.6, "GTX 10": 0.6, "Pascal": 0.6,
    "RTX 2060": 0.8, "RTX 3050": 0.8, "Turing": 0.85,
}

# advertised memory bandwidth (GB/s) by GPU family — decode is
# bandwidth-bound, so this (not just VRAM size) predicts per-hop speed
# and identifies the pipeline straggler. Curie for live clocks would be
# nvidia-smi clocks.current.sm; throttling shows up as util high +
# clocks low, which stats_collector already surfaces via util/temp.
def _balanced_score(tps, pp_tps, pp_tps_long=0):
    """Balanced objective for turn quality: geometric mean of decode and
    prefill throughput. Both must improve together; neither can mask a
    collapse in the other. Falls back to decode for non-generative models."""
    t = float(tps or 0)
    p = float(pp_tps or 0)
    l = float(pp_tps_long or 0)
    if p > 0 and l > 0:
        p = (p * l) ** 0.5
    elif p <= 0:
        p = l
    if t > 0 and p > 0:
        return round((t * p) ** 0.5, 2)
    return round(t, 2)


BANDWIDTH_GBS = [
    ("RTX 4080", 717), ("RTX 3080 TI", 912), ("RTX 3080", 760),
    ("RTX 3070 TI", 608), ("RTX 3070", 448), ("RTX 3060 TI", 448),
    ("RTX 3060", 360), ("RTX 2080 SUPER", 496), ("RTX 2080", 448),
    ("RTX 2070", 448), ("RTX 2060 SUPER", 448), ("RTX 2060", 336),
    ("RTX 3050", 224), ("GTX 1080 TI", 484), ("GTX 1080", 320),
    ("GTX 1070", 256), ("GTX 1660", 288),
]


def _bandwidth_gbs(gpu_name):
    name = (gpu_name or "").upper().replace("NVIDIA GEFORCE ", "")
    for key, bw in BANDWIDTH_GBS:
        if key in name:
            return bw
    return 0  # unknown: excluded from bandwidth math, VRAM weight only


def _derate(gpu_name):
    for key, factor in SLOW_GPU_DERATE.items():
        if key.lower() in (gpu_name or "").lower():
            return factor
    return 1.0


def _model_bytes(resolved_path):
    """weights + mmproj companion bytes (0 when missing)."""
    try:
        total = 0
        for p in gguf_inspect.shard_paths(resolved_path):
            if os.path.exists(p):
                total += gguf_inspect.weight_bytes(p)
        return total
    except Exception:
        try:
            return os.path.getsize(resolved_path)
        except OSError:
            return 0


def _kv_per_token(resolved_path, meta, cache_type="q8_0"):
    """Bytes of KV per context token for full-attention blocks."""
    bpt = {"q8_0": 1.0625, "f8_e4m3": 1.0, "q4_0": 0.5625,
           "iq4_nl": 0.5625, "q5_0": 0.6875, "q5_1": 0.6875,
           "f16": 2.0, "bf16": 2.0, "f32": 4.0}.get(str(cache_type), 1.0625)
    try:
        n_full, _, _ = gguf_inspect.block_attention_kinds(resolved_path)
    except Exception:
        n_full = int(meta.get("qwen35.block_count")
                     or meta.get("llama.block_count") or 32)
    kv_heads = 0
    klen = vlen = 0
    for k, v in meta.items():
        kl = str(k).lower()
        if kl.endswith("attention.head_count_kv") and isinstance(v, int):
            kv_heads = v
        if kl.endswith("attention.key_length") and isinstance(v, int):
            klen = v
        if kl.endswith("attention.value_length") and isinstance(v, int):
            vlen = v
    if not (kv_heads and klen and vlen):
        # fallback: ~128 dim per head, GQA 8
        kv_heads, klen, vlen = 8, 128, 128
    return n_full * (kv_heads * klen + kv_heads * vlen) * bpt


def _hardware_vram(servers, device_order=""):
    """Usable VRAM map for selected chips: [(label, free_gb, total_gb)]."""
    machines = {m["name"]: m for m in cfg.machines.all()}
    selected = [s for s in (servers or []) if s in machines]
    if not selected:
        raise ValueError("no servers selected — pick hardware in the form first")
    # chips restrict to chosen GPUs; empty device_order = all GPUs of servers
    chips = [c.strip() for c in (device_order or "").split(",") if c.strip()]
    out = []
    for name in selected:
        m = machines[name]
        det = m.get("detected") or {}
        names = det.get("gpu_names") or []
        total = float(det.get("vram_total_gb") or 0)
        # live free when reachable, else assume 90% free
        try:
            live = stats_collector.machine_stats(m)
            live_gpus = live.get("gpus") or []
        except Exception:
            live, live_gpus = None, []
        gpu_ids = [d.strip() for d in (m.get("gpu") or "").split(",") if d.strip()]
        if chips:
            wanted = set()
            for tok in chips:
                if "-" in tok:
                    mn, res = tok.rsplit("-", 1)
                    if mn.strip() == name and res.strip().startswith(("CUDA", "ROC", "GPU")):
                        wanted.add(res.strip())
            if wanted:
                gpu_ids = sorted(wanted)
        n = len(gpu_ids) or 1
        per_total = total / n if total else 0
        for i, gid in enumerate(gpu_ids):
            gname = names[i] if i < len(names) else gid
            # Estimate against TOTAL vrAM minus a small system reserve, NOT
            # live free: live free is polluted when a model is already
            # loaded (we'd conclude nothing fits). Live free is reported
            # for display only.
            free = max(0.0, per_total - 0.5)
            live_free = None
            for g in live_gpus:
                if str(g.get("index")) == "".join(c for c in gid if c.isdigit()):
                    live_free = round(max(0.0, g.get("mem_total_gb", 0) - g.get("mem_used_gb", 0)), 1)
            out.append({"label": f"{name}-{gid}", "name": gname,
                        "free_gb": round(free, 1), "total_gb": round(per_total, 1),
                        "live_free_gb": live_free,
                        "bw_gbs": _bandwidth_gbs(gname),
                        "pcie": _pcie_info(m),
                        "weight": round(max(0.5, per_total * _derate(gname)), 2)})
    if not out:
        raise ValueError("no GPUs selected — pick hardware in the form first")
    return out


def _cpu_ram_budget(servers, device_order=""):
    """Usable RAM (GB) for a CPU-only placement (no accelerator chips).

    Used when a model targets a GPU-less box (Raspberry Pi, CPU/RAM-only
    host) so the math estimate can still pick a context instead of
    erroring with 'no GPUs selected'."""
    machines = {m["name"]: m for m in cfg.machines.all()}
    selected = [s for s in (servers or []) if s in machines]
    chips = [c.strip() for c in (device_order or "").split(",") if c.strip()]
    wanted = set()
    for tok in chips:
        if "-" not in tok:
            continue
        mn, res = tok.rsplit("-", 1)
        if res == "RAM" and mn in selected:
            wanted.add(mn)
    if not wanted:
        wanted = set(selected)
    total = 0.0
    for name in wanted:
        m = machines.get(name) or {}
        det = m.get("detected") or {}
        try:
            total += float(det.get("ram_total_gb")
                           or m.get("ram_total_gb") or 0)
        except (TypeError, ValueError):
            pass
    return total * RAM_USABLE_FRAC


def safe_defaults(base_path, servers, device_order="", target_os="linux",
                 existing_flags=None):
    """Safe starting flags for a new/existing model (no loads).

    ctx-size is the USER's (locked, non-negotiable); cache-type is only
    a starting point (stage 2b measures q8/f16/q4). Tune optimizes
    placement/spec/batches around them, never sacrifices ctx."""
    existing_flags = existing_flags or {}
    resolved = path_resolver.resolve_local(base_path, target_os)
    try:
        meta = gguf_inspect.metadata(resolved)
    except Exception:
        meta = {}
    try:
        has_mtp = gguf_inspect.has_mtp_layers_anywhere(resolved)
    except Exception:
        has_mtp = False
    model_max = 262144
    for k, v in meta.items():
        if str(k).lower().endswith(("context_length", "n_ctx_train")) \
                and isinstance(v, int) and v > 0:
            model_max = min(model_max, v)
    flags = {
        "flash-attn": "on", "jinja": True,
        "parallel": 1, "split-mode": "layer",
        # verbose logging = ground truth for the Flow Visualizer
        # (upstream token-stream fallback on single-GPU models)
        "-v": True, "log-timestamps": True, "log-prefix": True,
    }
    # batch/ubatch: fill ONLY when missing. A tuned value must survive
    # safe-defaults (overwriting it un-tested the winner and evicted it
    # from the search space entirely). Safe pair: 1024/1024 (uniform,
    # no VRAM heuristic — keeps first-load predictable).
    if not existing_flags.get("batch-size"):
        flags["batch-size"] = DEFAULT_BATCH
    if not existing_flags.get("ubatch-size"):
        flags["ubatch-size"] = DEFAULT_UBATCH
    if not (existing_flags.get("ctx-size") or existing_flags.get("c")):
        flags["ctx-size"] = min(32768, model_max)
    for ck in ("cache-type-k", "cache-type-v"):
        if not existing_flags.get(ck):
            flags[ck] = "q8_0"
    if has_mtp and not existing_flags.get("spec-type"):
        flags.update({"spec-type": "draft-mtp", "spec-draft-n-max": 2,
                      "spec-draft-ngl": 99})
    return {"tensor_split_mode": "fit", "fit_margin": 1024,
            "fit_ram_allow": 1024, "device_order_policy": "vram-first",
            "flags": flags, "has_mtp": has_mtp, "model_max_ctx": model_max}


def estimate(base_path, servers, device_order="", target_os="linux",
             cache_type="q8_0", mmproj_raw=""):
    """Math-only max-ctx estimate (0 loads). Returns breakdown + split."""
    if not servers:
        raise ValueError("no servers selected — pick hardware in the form first")
    resolved = path_resolver.resolve_local(base_path, target_os)
    if not os.path.exists(resolved):
        raise ValueError(f"model file not found: {resolved}")
    meta = gguf_inspect.metadata(resolved)
    model_max = 262144
    for k, v in meta.items():
        if str(k).lower().endswith(("context_length", "n_ctx_train")) \
                and isinstance(v, int) and v > 0:
            model_max = min(model_max, v)
    weights = _model_bytes(resolved)
    mmproj_b = 0
    if mmproj_raw:
        try:
            mmproj_b = _model_bytes(path_resolver.resolve_local(mmproj_raw, target_os))
        except Exception:
            mmproj_b = 0
    kv_tok = _kv_per_token(resolved, meta, cache_type)
    try:
        ssm_b = gguf_inspect.ssm_state_bytes(resolved, meta)
    except Exception:
        ssm_b = 0
    draft_b = int(weights * 0.06)  # MTP draft heads + buffers, ~6% heuristic
    try:
        gpus = _hardware_vram(servers, device_order)
    except ValueError:
        # No accelerator chips selected: this can be a legitimate CPU-only
        # box (Raspberry Pi / RAM-only host). Budget against host/peer RAM
        # instead of failing the estimate outright.
        gpus = []
    if gpus:
        usable = sum(g["free_gb"] for g in gpus) * 1024**3 * HEADROOM_FRac
        # integer split weights proportional to derated VRAM (cf. #18273 4,3,3,4,4)
        w = [g["weight"] for g in gpus]
        scale = 18 / sum(w) if sum(w) else 1
        split = [max(1, round(x * scale)) for x in w]
        # pipeline straggler: slowest known-bandwidth hop gates every token
        known = [g for g in gpus if g.get("bw_gbs")]
        straggler = min(known, key=lambda g: g["bw_gbs"])["label"] if known else ""
        usable_ram_gb = 0
    else:
        ram_gb = _cpu_ram_budget(servers, device_order)
        if ram_gb <= 0:
            raise ValueError(
                "no usable VRAM or RAM selected — pick hardware in the form first")
        usable = ram_gb * 1024**3 * 0.9   # small headroom for the OS
        split, straggler = [], ""
        usable_ram_gb = round(usable / 1024**3, 1)
    fixed = weights + mmproj_b + ssm_b + draft_b
    best = 4096
    for ctx in CTX_LADDER:
        if ctx > model_max:
            continue
        need = fixed + kv_tok * ctx
        if need <= usable:
            best = ctx
            break
    # virtualization truth per box (Proxmox/KVM guests lie about PCIe
    # and hide cpufreq): measured Mbps is truth, vPCIe is not. Also flags
    # AVX-less guests (default kvm64 CPU type cripples llama.cpp CPU
    # kernels — Proxmox CPU type should be 'host').
    _by = {m["name"]: m for m in cfg.machines.all()}
    virt = {}
    for _nm in servers:
        _mm = _by.get(_nm)
        if _mm:
            virt[_nm] = virt_info(_mm)
    return {
        "model_max_ctx": model_max,
        "swa": has_swa(meta),
        "virt": virt,
        "recommended_ctx": best,
        "weights_gb": round(weights / 1024**3, 2),
        "mmproj_gb": round(mmproj_b / 1024**3, 2),
        "ssm_gb": round(ssm_b / 1024**3, 2),
        "kv_per_token_kb": round(kv_tok / 1024, 1),
        "kv_at_ctx_gb": round(kv_tok * best / 1024**3, 2),
        "usable_vram_gb": round(usable / 1024**3, 1) if gpus else 0,
        "usable_ram_gb": usable_ram_gb,
        "gpus": gpus,
        "straggler": straggler,
        "suggested_split": split,
        "suggested_ubatch": DEFAULT_UBATCH,
        "ctx_ladder": [c for c in CTX_LADDER if c <= model_max],
    }


# ---------------- live verify (background job, few loads) ----------------
_JOBS = {}
# Re-entrant: helpers that take it (job_status -> _job) are also called by
# code that already holds it (start_tune returning the running job's
# status). With a plain Lock that second acquire hung the thread forever
# and, through the status route, the whole web app.
_JOB_LOCK = threading.RLock()
# One live Tune at a time per farm process: concurrent tunes contend for
# the same GPUs and corrupt each other's measurements. Different models
# can still be tuned sequentially.
_TUNE_SERIAL = threading.Lock()
# Modality of the model currently being tuned: text generation is the
# default; embedding models get an embeddings bench; other non-generative
# modalities (ASR/TTS) skip the decode search rather than fail every rung.
_TUNE_MODALITY = "text"


def _job(model_id):
    with _JOB_LOCK:
        return _JOBS.get(model_id)


def job_status(model_id):
    j = _job(model_id)
    if not j:
        return {"model_id": model_id, "state": "idle"}
    return {k: v for k, v in j.items() if k not in ("thread", "form", "form_base")}


def running_tunes():
    """tunes still running, for a page that was reloaded mid-tune: it reopens their progress, and puts a form
    tune's result back into the form it was started from"""
    with _JOB_LOCK:
        return [{"model_id": mid, "engine": j.get("engine", "stock"), "started": j.get("started"),
                 "form": j.get("form"), "variant": j.get("variant"), "base_model": j.get("base_model"),
                 "title": j.get("title")}
                for mid, j in _JOBS.items() if j.get("state") == "running"]


def _wait_healthy(port, timeout_s=900, interval_s=3, proc=None, model_id=None):
    """Port-open is NOT enough: llama-server binds the port while still
    loading weights (health -> 503 'Loading model'). Poll /health until
    status ok so the bench never runs against a loading server.
    proc: the server process; when it exits (e.g. out of memory while
    allocating the KV cache) stop at once instead of polling a dead port
    until the timeout. model_id: stop too when that tune is cancelled."""
    import urllib.error
    t0 = time.time()
    last = "no response yet"
    while time.time() - t0 < timeout_s:
        if proc is not None and proc.poll() is not None:
            return False, f"server exited during load (code {proc.returncode}); last: {last}"
        if model_id is not None and _cancelled(model_id):
            return False, "tune cancelled during load"
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/health", timeout=10) as r:
                body = r.read().decode("utf-8", "replace")
                if '"status"' in body and '"ok"' in body:
                    return True, body[:120]
                last = body[:120]
        except urllib.error.HTTPError as e:
            try:
                last = f"HTTP {e.code}: {e.read().decode()[:120]}"
            except Exception:
                last = f"HTTP {e.code}"
        except Exception as e:
            last = str(e)[:120]
        time.sleep(interval_s)
    return False, last


def _cache_dir():
    """Local SSD cache dir for tune rungs. Uses an explicit override, then
    the per-user data dir — NOT tempfile (which can be tmpfs/RAM and would
    copy a multi-GB model into memory)."""
    base = (os.environ.get("LLAMA_TUNE_CACHE")
            or os.path.join(data_dir(), "tune-cache"))
    return base


def _local_file_cache(model_id, *raw_paths, target_os="linux",
                      require_local_master=True):
    """Copy model artifacts to local SSD once per tune so every rung
    loads from disk instead of CIFS. Returns {resolved_orig: local_path}.

    Storage safety (never break the user's disk):
    - OS-aware temp dir (Windows TEMP, not /tmp).
    - pre-flight: TOTAL bytes vs free with 1.2x factor; per-file recheck
      (another process may have filled the disk between).
    - remote-master guard: local copies are pointless when llama-server
      runs on another box (it can't read our disk) — skipped with a log.
    - Skips copies that don't fit — falls back to orig paths."""
    import shutil
    if require_local_master:
        try:
            master = None
            for m in cfg.machines.all():
                if m.get("role") == "master":
                    master = m
                    break
            if master is not None:
                import local_node as _ln
                if not _ln.is_local(master):
                    _log(model_id, "local cache: master is remote — "
                                   "local copies wouldn't be visible to it, "
                                   "loading over network")
                    return {}
        except Exception:
            pass
    cache_dir = _cache_dir()
    mapping = {}
    try:
        os.makedirs(cache_dir, exist_ok=True)
    except OSError as e:
        _log(model_id, f"local cache: cannot create {cache_dir}: {e}")
        return mapping
    # pre-flight total (skip stat failures open: per-file check remains)
    try:
        _sizes = {}
        for raw in raw_paths:
            if not raw:
                continue
            try:
                _o = path_resolver.resolve_local(raw, target_os)
            except Exception:
                continue
            if os.path.exists(_o) and not _o.startswith(cache_dir):
                try:
                    _sz = os.path.getsize(_o)
                    _d = os.path.join(cache_dir, os.path.basename(_o))
                    # a copy already in the cache (an earlier or cancelled
                    # tune) needs no new space: counting it again made a
                    # re-tune of the same model load over the network
                    if not (os.path.exists(_d) and os.path.getsize(_d) == _sz):
                        _sizes[_o] = _sz
                except OSError:
                    pass
        if _sizes:
            try:
                _free = shutil.disk_usage(cache_dir).free
            except OSError:
                _free = -1
            _need = sum(_sizes.values()) * 1.2
            if 0 <= _free < _need:
                _log(model_id, f"local cache: need {_need/1024**3:.1f}GB, "
                               f"only {_free/1024**3:.1f}GB free on "
                               f"{cache_dir} — loading over network")
                return mapping
    except Exception:
        pass
    for raw in raw_paths:
        if not raw:
            continue
        try:
            orig = path_resolver.resolve_local(raw, target_os)
        except Exception:
            continue
        if not os.path.exists(orig) or orig.startswith(cache_dir):
            continue
        try:
            size = os.path.getsize(orig)
        except OSError:
            continue
        dest = os.path.join(cache_dir, os.path.basename(orig))
        try:
            if (os.path.exists(dest)
                    and os.path.getsize(dest) == size):
                mapping[orig] = dest
                continue
            free = shutil.disk_usage(cache_dir).free
            if free < size * 1.2:
                _log(model_id, f"local cache: only {free/1024**3:.0f}GB free, "
                               f"skipping copy of {os.path.basename(orig)} "
                               f"({size/1024**3:.1f}GB) — loading over network")
                continue
            _log(model_id, f"local cache: copying {os.path.basename(orig)} "
                           f"({size/1024**3:.1f}GB) to SSD...")
            if not _copy_cancellable(model_id, orig, dest):
                _log(model_id, "local cache: copy stopped, the tune was cancelled")
                return mapping
            mapping[orig] = dest
            _log(model_id, "local cache: copy done")
        except Exception as e:
            _log(model_id, f"local cache copy failed: {e} — using network path")
    return mapping


def _copy_cancellable(model_id, src, dest, chunk=64 << 20):
    """copy src to dest through dest.part, checking for a cancel between chunks: a multi-GB copy must not make
    Cancel wait for it. False (nothing left behind) when the tune was cancelled."""
    part = dest + ".part"
    try:
        with open(src, "rb") as fi, open(part, "wb") as fo:
            while True:
                if _cancelled(model_id):
                    break
                b = fi.read(chunk)
                if not b:
                    os.replace(part, dest)
                    return True
                fo.write(b)
    except BaseException:
        if os.path.exists(part):
            os.remove(part)
        raise
    os.remove(part)
    return False


def _bench_tps(port, timeout=120):
    """True decode speed. Uses server-reported predicted_per_second when
    available (immune to prefill/request overhead); wall-clock fallback
    otherwise. Prompt forces a long numeric run so we never bench a
    3-token 'Paris.' completion (that measured overhead, not tok/s)."""
    body = _json.dumps({
        "prompt": "Write the numbers from 1 to 200 in order, one per line:",
        "n_predict": 64, "temperature": 0,
        "ignore_eos": True, "cache_prompt": False,
    }).encode()
    t0 = time.time()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/completions", data=body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = _json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    dt = max(0.01, time.time() - t0)
    timings = data.get("timings") or {}
    pred = timings.get("predicted_n", 0) or 0
    text = data.get("content", "") or ""
    if not pred:
        # rough fallback: ~4 chars/token
        pred = max(1, len(text) // 4)
    reported = timings.get("predicted_per_second", 0) or 0
    tps = round(reported, 1) if reported else round(pred / dt, 1)
    # prefill side (turn-time objective: decode-only ranking picks wrong
    # winners for agent/chat workloads — record prompt speed too)
    pp_ms = timings.get("prompt_ms", 0) or 0
    pp_n = timings.get("prompt_n", 0) or 0
    pp_tps = round(pp_n / (pp_ms / 1000), 1) if pp_ms > 0 and pp_n > 0 else 0
    # representative prefill probe: 512-token prompt, 1 gen token.
    # effective throughput for a (P+G) turn: (P+G)/(P/pp + G/tg) is the
    # ranking metric (best TOTAL speed), decode alone is not.
    eff, eff_p, eff_g = tps, pp_n, pred
    try:
        _probe_body = _json.dumps({
            "prompt": ("Explain ambition in one long paragraph. " * 64),
            "n_predict": 1, "temperature": 0}).encode()
        _req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/completions", data=_probe_body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(_req, timeout=timeout) as _r:
            _data = _json.loads(_r.read().decode("utf-8", "replace"))
        _pt = (_data.get("timings") or {})
        _ppn, _ppm = _pt.get("prompt_n", 0) or 0, _pt.get("prompt_ms", 0) or 0
        if _ppn > 100 and _ppm > 0:
            eff_p = _ppn
            pp_tps = round(_ppn / (_ppm / 1000), 1)
            eff_g = pred or 64
            if pp_tps > 0 and tps > 0:
                eff = round((eff_p + eff_g)
                            / (eff_p / pp_tps + eff_g / tps), 1)
    except Exception:
        pass
    # Long-prefill probe: prompt speed often falls at 4k+ contexts. Keep it
    # separate from the 512-ish turn score, but include it in the balanced
    # objective so a config cannot win on short-prompt PP alone.
    pp_tps_long = 0
    try:
        _long_body = _json.dumps({
            "prompt": ("Explain ambition in one long paragraph. " * 512),
            "n_predict": 1, "temperature": 0,
            "cache_prompt": False}).encode()
        _long_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/completions", data=_long_body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(_long_req, timeout=timeout) as _lr:
            _ld = _json.loads(_lr.read().decode("utf-8", "replace"))
        _lt = (_ld.get("timings") or {})
        _lpn, _lpm = _lt.get("prompt_n", 0) or 0, _lt.get("prompt_ms", 0) or 0
        if _lpn > 500 and _lpm > 0:
            pp_tps_long = round(_lpn / (_lpm / 1000), 1)
    except Exception:
        pass
    if pred < 16:
        # validity guard (DoE practice: reject physically meaningless rows
        # instead of averaging them in) — a <16-token completion is
        # overhead-dominated, not a decode measurement (cf. the 3-token bug)
        return {"ok": False, "error": f"too few tokens ({pred})",
                "tokens": pred}
    accept = None
    for k in ("draft_acceptance", "acceptance_rate"):
        if k in timings:
            accept = timings[k]
    score = _balanced_score(tps, pp_tps, pp_tps_long)
    return {"ok": True, "tps": tps, "seconds": round(dt, 1),
            "tokens": pred, "acceptance": accept,
            "pp_tps": pp_tps, "pp_tps_long": pp_tps_long,
            "score": score, "eff": eff, "eff_p": eff_p, "eff_g": eff_g,
            "measured": "server" if reported else "wall"}


def _bench_embedding(port, timeout=120):
    """Throughput for embedding models (/v1/embeddings), which have no
    /v1/completions decode path. Ranked on embeddings/sec."""
    body = _json.dumps({
        "model": "tune",
        "input": [f"benchmark passage {i}" for i in range(16)],
    }).encode()
    t0 = time.time()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/embeddings", data=body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = _json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    dt = max(0.01, time.time() - t0)
    n = len(data.get("data") or [])
    if n < 4:
        return {"ok": False, "error": f"too few embeddings ({n})",
                "tokens": n}
    tps = round(n / dt, 2)
    return {"ok": True, "tps": tps, "seconds": round(dt, 2), "tokens": n,
            "pp_tps": 0, "pp_tps_long": 0, "score": tps,
            "eff": tps, "measured": "wall"}


def _model_modality(flags, meta):
    """text | embedding | audio. Detect from explicit flags first, then
    the GGUF architecture (whisper/asr/audio/tts)."""
    f = flags or {}
    if f.get("embeddings"):
        return "embedding"
    arch = str((meta or {}).get("general.architecture", "")).lower()
    if any(x in arch for x in ("asr", "whisper", "audio", "tts", "speech")):
        return "audio"
    return "text"


def cancel_tune(model_id):
    """Flag a running tune to stop after the current rung (no save) and
    fail-fast the current bench server so it doesn't sit through a load."""
    import subprocess
    with _JOB_LOCK:
        j = _JOBS.get(model_id)
        if not j or j.get("state") != "running":
            return {"model_id": model_id, "state": (j or {}).get("state", "idle"),
                    "cancelled": False}
        j["cancel"] = True
        port = j.get("port", 18399)
    try:
        if os.name == "nt":
            # no pkill on Windows: taskkill by port-matching window title is
            # unreliable; the bench server dies with the trial timeout anyway.
            pass
        else:
            subprocess.run(["pkill", "-f", f"llama-server.*--port {port}"],
                           timeout=10)
    except Exception:
        pass
    return {"model_id": model_id, "state": "cancelling", "cancelled": True}


def _cancelled(model_id):
    with _JOB_LOCK:
        return bool((_JOBS.get(model_id) or {}).get("cancel"))


def _pick_port(wanted):
    """Free test port: skip ports held by other running tunes or anything
    already listening (two concurrent tunes must never share a port —
    benches would measure the wrong server)."""
    import socket as _so
    used = {j.get("port") for j in _JOBS.values()
            if j.get("state") == "running" and j.get("port")}
    for _ in range(50):
        if wanted in used:
            wanted += 1
            continue
        try:
            with _so.create_connection(("127.0.0.1", wanted), timeout=1):
                wanted += 1  # something listening: skip
                continue
        except OSError:
            return wanted
    return wanted


def start_tune(model_id, target_tps=None, port=18399,
               try_mtp_off=True, force_probe=False, ctx_size=None, form_model=None,
               variant=None):
    """Background tune: math estimate -> staged live search
    (ctx, then MTP, then ubatch, then fallbacks). Saves winner.
    target None = topology default (25 local single-box, 20 over RPC).
    A model whose llama_bin is the Cascade server is tuned by Cascade's own
    probe + planner instead (cascade_tune); force_probe re-probes even when
    a cached probe report matches; ctx_size (the page's Context field)
    is the context it plans for, else the model's saved ctx-size.
    form_model: a Cascade model as it is on the page, unsaved; its tune
    saves nothing and hands the result back for the form."""
    import rpc_manager  # deferred: imports config_loader too
    import cascade_tune
    if (variant or "").strip():
        return _start_variant_tune(model_id, variant.strip(), target_tps, port, try_mtp_off,
                                   force_probe, form_model)
    if form_model is not None and cascade_tune.is_cascade_bin(form_model.get("llama_bin")):
        model = dict(form_model, model_id=model_id)
    else:
        form_model = None
        model = cfg.get_model(model_id)
    if model is None:
        raise ValueError(f"model '{model_id}' not found")
    if not model.get("servers"):
        raise ValueError("no servers selected — pick hardware in the form first")
    if cascade_tune.is_cascade_bin(model.get("llama_bin")):
        return cascade_tune.start(model_id, port, force_probe, ctx=ctx_size, model=form_model)
    if target_tps is None:
        try:
            _master, _peers = rpc_manager._split_servers(model.get("servers"))
            target_tps = (TARGET_TPS_LOCAL if not _peers
                          else TARGET_TPS_RPC)
        except ValueError:
            target_tps = TARGET_TPS_DEFAULT
    with _JOB_LOCK:
        if _JOBS.get(model_id, {}).get("state") == "running":
            return job_status(model_id)
        port = _pick_port(port)
        _JOBS[model_id] = {"model_id": model_id, "state": "running",
                           "log": [], "target_tps": target_tps, "port": port, "started": time.time(),
                           "progress": {"pct": 1, "step": "starting", "items": {}}}
    _log(model_id, f"tune port {port}")
    t = threading.Thread(target=_tune_worker,
                         args=(model_id, target_tps, port, try_mtp_off),
                         daemon=True)
    with _JOB_LOCK:
        _JOBS[model_id]["thread"] = t
    t.start()
    return job_status(model_id)


def _code_rev():
    """Source mtime of this file: logged at job start so a result can
    always be traced to the exact code that produced it (edits need an
    app restart — deferred import still caches the module)."""
    try:
        return time.strftime("%H:%M:%S", time.localtime(os.path.getmtime(
            os.path.abspath(__file__))))
    except OSError:
        return "?"


def _log(model_id, msg):
    with _JOB_LOCK:
        j = _JOBS.get(model_id)
        if j is not None:
            j.setdefault("log", []).append(
                f"{time.strftime('%H:%M:%S')} {msg}")
            j["log"] = j["log"][-200:]


# share of the stock search done when a stage starts (stages run in this order; some are skipped)
STAGE_PCT = {"stage0": 3, "stage1": 8, "stage2": 18, "stage2c": 24, "stage2b": 28, "stage3": 36, "stage3b": 42,
             "stage3c": 48, "stage3d": 56, "stage4": 64, "stage4b": 70, "stage4c": 76, "stage5": 80, "stage5b": 84,
             "stage5c": 88, "stage5d": 92}


def set_progress(model_id, pct=None, step=None, items=None):
    """progress shown while a Tune runs: pct only moves forward; step is the current action; items is a per-machine
    state map (Cascade probes)"""
    with _JOB_LOCK:
        j = _JOBS.get(model_id)
        if j is None:
            return
        p = j.setdefault("progress", {"pct": 0, "step": "", "items": {}})
        if pct is not None:
            p["pct"] = max(p.get("pct", 0), min(100, int(pct)))
        if step is not None:
            p["step"] = str(step)
        if items:
            p.setdefault("items", {}).update(items)


def _parse_placement(bench_log):
    """Actual layer placement from llama-server output — the ground truth
    our math only estimates. Presence of 'to CPU' here is the definitive
    RAM-spill answer (better than VRAM snapshots between rungs)."""
    hits = []
    try:
        with open(bench_log, encoding="utf-8", errors="replace") as f:
            for line in f:
                ll = line.lower()
                if ("offloading" in ll or "buffer size" in ll
                        or "to cpu" in ll or "fit_params" in ll
                        or "failed to fit" in ll or "ggml_gallocr" in ll):
                    hits.append(line.strip().split(" I ", 1)[-1][:160])
    except OSError:
        pass
    return hits[-8:]


def _temp_note():
    """Master GPU temp + VRAM in one line (methodology: record peak
    accelerator state per rung; temp also flags thermal confounding)."""
    try:
        import subprocess
        p = subprocess.run(
            ["nvidia-smi",
             "--query-gpu=temperature.gpu,memory.used",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10)
        temps, mems = [], []
        for line in p.stdout.splitlines():
            parts = [x.strip() for x in line.split(",")]
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                temps.append(int(parts[0]))
                mems.append(int(parts[1]))
        if not temps:
            return ""
        mx = max(temps)
        flag = " THERMAL?" if mx > 83 else ""
        return (f" [gpu °C max={mx}{flag} | "
                f"vram={max(mems)/1024:.1f}GB]")
    except Exception:
        return ""


def _note_temp_c(note):
    """Extract max temp int from a _temp_note string (for history CSV)."""
    import re as _re
    m = _re.search(r"max=(\d+)", note or "")
    return m.group(1) if m else ""


def _history_log(model_id, label, bench, max_temp="", trial=None):
    """Append-only rung history (survives app restarts,unlike the job log).
    results.csv-style: one row per rung, measured numbers only. Carries
    the hardware fingerprint so reuse never crosses topologies."""
    try:
        import csv
        p = _generated_path("tune-history.csv")
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as _hf:
                    _head = _hf.readline()
                if "score" not in _head:
                    os.replace(p, p + ".legacy")
            except Exception:
                pass
        new = not os.path.exists(p)
        with open(p, "a", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time", "model_id", "label", "tps", "tps2",
                            "tokens", "measured", "max_temp_c", "ok", "hwfp",
                            "pp_tps", "pp_tps_long", "score"])
            w.writerow([time.strftime("%Y-%m-%dT%H:%M:%S"), model_id, label,
                        bench.get("tps", ""), bench.get("tps2", ""),
                        bench.get("tokens", ""), bench.get("measured", ""),
                        max_temp, bool(bench.get("ok")),
                        _hw_fingerprint(trial) if trial is not None else "",
                        bench.get("pp_tps", ""), bench.get("pp_tps_long", ""),
                        bench.get("score", "")])
    except Exception:
        pass


def _fit_print(model_id, base_path, extra_args=None, target_os="linux"):
    """Exact per-device placement from llama.cpp itself (llama-fit-params
    --fit-print), replacing guesswork for the fit verdict. Returns the raw
    output tail (or '' when the binary lacks the tool). Best-effort."""
    import subprocess
    try:
        resolved = path_resolver.resolve_local(base_path, target_os)
    except Exception:
        return ""
    tool = _bin_path("llama-fit-params")
    if not os.path.exists(tool):
        return ""
    try:
        p = subprocess.run(
            [tool, "-m", resolved, "--fit-print", "on"] + (extra_args or []),
            capture_output=True, text=True, timeout=120)
        out = (p.stdout or "") + (p.stderr or "")
        lines = [l.strip() for l in out.splitlines()
                 if l.strip().startswith(("llama_params_fit", "llama_fit",
                                          "Printing", "-c ", "-ngl", "-ts "))]
        return "\n".join(lines[-14:])
    except Exception as e:
        return f"fit-print failed: {e}"


def _seed_path(model_id):
    safe = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in model_id)
    os.makedirs(cfg.MODELS_DIR, exist_ok=True)
    return under(cfg.MODELS_DIR, f"{safe}.seed")


def snapshot_seed(model_id):
    """Freeze the CURRENT saved config as the known-good reference.
    Tune measures the seed first every run: the live config must BEAT it
    to replace it — a drifted baseline can never again cement itself."""
    import shutil
    model = cfg.get_model(model_id)
    if model is None:
        raise ValueError(f"model '{model_id}' not found")
    src = os.path.join(cfg.MODELS_DIR, f"{model_id}.yaml")
    dst = _seed_path(model_id)
    shutil.copyfile(src, dst)
    return {"model_id": model_id, "seed": dst}


def _load_seed(model_id):
    import yaml as _yaml
    p = _seed_path(model_id)
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return _yaml.safe_load(f) or None
    except Exception:
        return None


def _priors_path():
    return _generated_path("tune-priors.json")


def load_priors():
    """Win/run counts per (arch, stage, option): what worked before on
    this hardware family. Orders future stages best-first so a cancelled
    or target-early-exited tune still banked the likely winners."""
    import json as _js
    try:
        p = _priors_path()
        if os.path.exists(p):
            return _js.load(open(p))
    except Exception:
        pass
    return {}


def save_prior(arch, stage, option, won):
    try:
        import json as _js
        priors = load_priors()
        a = priors.setdefault(arch or "unknown", {})
        s = a.setdefault(stage, {})
        o = s.setdefault(option, {"runs": 0, "wins": 0})
        o["runs"] += 1
        if won:
            o["wins"] += 1
        _js.dump(priors, open(_priors_path(), "w"))
    except Exception:
        pass


def prior_rate(priors, arch, stage, option):
    o = ((priors.get(arch) or {}).get(stage) or {}).get(option)
    if not o or not o.get("runs"):
        return None
    return o["wins"] / o["runs"]


def order_by_priors(priors, arch, stage, options, key=None):
    """Best-first by prior win rate; unknown options keep relative order
    after known ones (exploration preserved, exploitation first)."""
    key = key or (lambda o: str(o))
    scored = []
    for i, o in enumerate(options):
        r = prior_rate(priors, arch, stage, key(o))
        scored.append((0 if r is None else 1, -(r or 0), i, o))
    scored.sort()
    return [o for _, _, _, o in scored]
def _hw_fingerprint(trial):
    """Hardware+topology fingerprint for a trial: servers, device order,
    placement mode/weights. History-reuse must match this — the same
    label on different hardware is a DIFFERENT measurement (this exact
    mix-up once condemned an RPC config with local-only numbers)."""
    import hashlib as _hl
    parts = [
        ",".join(trial.get("servers") or []),
        trial.get("device_order") or "",
        trial.get("device_order_policy") or "",
        trial.get("tensor_split_mode") or "",
        trial.get("tensor_split") or "",
    ]
    # a lookup key for tune history, not security; changing it would orphan saved history
    return _hl.md5("|".join(parts).encode(), usedforsecurity=False).hexdigest()[:10]


# Dimensions that caused the 5→24 tok/s incident when they drifted.
# Compared seed-vs-live at every Tune start; placement-affecting drift
# is HIGH severity (it silently re-numbers RPC devices and relocates
# the output head + draft layers).
DRIFT_KEYS_FLAGS = ("ctx-size", "batch-size", "ubatch-size", "spec-type",
                    "spec-draft-n-max", "spec-draft-ngl",
                    "spec-draft-device", "cache-type-k", "cache-type-v",
                    "flash-attn", "split-mode", "n-gpu-layers", "ngl",
                    "cpu-moe", "n-cpu-moe", "moe-cache-mib",
                    "moe-cache-cpu-share")
DRIFT_KEYS_TOP = ("tensor_split_mode", "tensor_split", "device_order",
                  "device_order_policy", "servers", "fit_margin",
                  "fit_ram_allow")


def drift_check(model_id):
    """Diff live config against its frozen seed. Returns
    {"seed": bool, "drifts": [{"key", "seed", "live", "severity"}]}.
    HIGH = placement/topology (order, numbering, mode, ngl, spec);
    MEDIUM = perf flags (batch, threads); LOW = the rest."""
    seed = _load_seed(model_id)
    if not seed:
        return {"seed": False, "drifts": []}
    live = cfg.get_model(model_id) or {}
    drifts = []

    def _norm(v):
        if isinstance(v, list):
            return ",".join(str(x) for x in v)
        return str(v if v is not None else "")

    for k in DRIFT_KEYS_TOP:
        s, lv = _norm(seed.get(k)), _norm(live.get(k))
        if s != lv:
            sev = ("HIGH" if k in ("tensor_split_mode", "tensor_split",
                                   "device_order", "device_order_policy",
                                   "servers") else "MEDIUM")
            drifts.append({"key": k, "seed": s, "live": lv,
                           "severity": sev})
    sf, lf = seed.get("flags", {}) or {}, live.get("flags", {}) or {}
    for k in DRIFT_KEYS_FLAGS:
        s, lv = _norm(sf.get(k)), _norm(lf.get(k))
        if s != lv:
            sev = ("HIGH" if k in ("spec-type", "spec-draft-n-max",
                                   "spec-draft-ngl", "spec-draft-device",
                                   "split-mode", "n-gpu-layers", "ngl")
                   else "MEDIUM")
            drifts.append({"key": f"flags.{k}", "seed": s, "live": lv,
                           "severity": sev})
    return {"seed": True, "drifts": drifts}


def _probe_cache():
    import json as _js
    p = _generated_path("net-probe.json")
    try:
        return (_js.load(open(p)) if os.path.exists(p) else {}), p
    except Exception:
        return {}, p


def _pcie_info(machine):
    """PCIe link ('g4x16') per machine, file-cached 7d, best-effort.
    VMs often report nothing (host-controlled) — empty string then."""
    import subprocess
    import json as _js
    cache, cache_p = _probe_cache()
    key = f"pcie-{machine.get('name', '?')}"
    hit = cache.get(key)
    if hit and time.time() - hit.get("ts", 0) < 7 * 86400:
        return hit.get("val", "")
    val = ""
    q = ("nvidia-smi --query-gpu=pcie.link.gen.current,"
         "pcie.link.width.current --format=csv,noheader,nounits")
    import local_node as _ln
    if machine is not None and not _ln.is_local(machine):
        try:
            val = (agent_client.system_detail(machine).get("pcie") or "")
        except Exception:
            val = ""
    else:
        try:
            p = subprocess.run(q.split(), capture_output=True, text=True,
                               timeout=10)
            tags = []
            for line in (p.stdout or "").splitlines():
                cells = [x.strip() for x in line.split(",")]
                if len(cells) == 2 and cells[0].isdigit() and cells[1].isdigit():
                    tags.append(f"g{cells[0]}x{cells[1]}")
            val = ",".join(tags)
        except Exception:
            val = ""
    cache[key] = {"val": val, "ts": time.time()}
    try:
        _js.dump(cache, open(cache_p, "w"))
    except Exception:
        pass
    return val


def probe_link_mbps(machine, size_mb=32):
    """Effective master->machine throughput (Mbps), file-cached 7d.
    Agent `/speedtest` transfer: measures the real path RPC tensors take,
    not the NIC label (virtio reports speed -1)."""
    import json as _js
    cache, cache_p = _probe_cache()
    name = machine.get("name", "?")
    hit = cache.get(name)
    if hit and time.time() - hit.get("ts", 0) < 7 * 86400:
        return hit["mbps"]
    mbps = 0
    import local_node as _ln
    if machine is not None and not _ln.is_local(machine):
        try:
            mbps = agent_client.speedtest(machine, size_mb) or 0
        except Exception:
            mbps = 0
    # local: not a network hop
    cache[name] = {"mbps": mbps, "ts": time.time()}
    try:
        _js.dump(cache, open(cache_p, "w"))
    except Exception:
        pass
    return mbps


def has_avx(flags):
    """whether a CPU flags list (lscpu / cpuinfo, space separated) has AVX"""
    return "avx" in str(flags or "").split()


def virt_info(machine=None):
    """Virtualization + CPU truth for a box (Proxmox/KVM guests lie about
    PCIe link state and hide cpufreq — measured Mbps is truth, vPCIe is
    not). Returns dict; best-effort, never raises."""
    import subprocess
    info = {"virt": "", "cpu": "", "rebar": "", "avx": None}
    import local_node as _ln
    if machine is not None and not _ln.is_local(machine):
        try:
            d = agent_client.system_detail(machine)
            flags = str(d.get("cpu_flags") or "")
            return {
                "virt": d.get("virt") or "bare?",
                "cpu": (str(d.get("cpu_model") or "") + " " + flags)[:160],
                "rebar": d.get("rebar") or "",
                "avx": has_avx(flags) if flags else None,
            }
        except Exception:
            return info
    try:
        if machine is None or _ln.is_local(machine):
            def run(cmd):
                p = subprocess.run(cmd.split(), capture_output=True,
                                   text=True, timeout=10)
                return p.stdout.strip()
        else:
            def run(cmd):
                return ""
        info["virt"] = run("systemd-detect-virt") or "bare?"
        cpu = run("lscpu -J")
        if cpu:
            import json as _js
            try:
                fields = {e.get("field", "").rstrip(":"): e.get("data", "")
                          for e in _js.loads(cpu).get("lscpu", [])}
                info["cpu"] = (fields.get("Model name", "") + " " +
                               fields.get("Flags", ""))[:160]
                if fields.get("Flags"):
                    info["avx"] = has_avx(fields["Flags"])
            except Exception:
                pass
        # Resizable BAR: large VRAM windows need it for full-speed access
        try:
            def _rebar():
                import subprocess as _sp
                q = ("nvidia-smi --query-gpu=pci.bar1_memory_total "
                     "--format=csv,noheader,nounits")
                if machine is None or _ln.is_local(machine):
                    p = _sp.run(q.split(), capture_output=True, text=True,
                                timeout=10)
                    return p.stdout.strip().splitlines()
                return []
            bars = _rebar()
            if bars:
                nums = [b.strip().split()[0] for b in bars
                        if b.strip()[:1].isdigit()]
                if nums:
                    info["rebar"] = ",".join(nums)
        except Exception:
            pass
    except Exception:
        pass
    return info


def has_moe_tensors(first_path):
    """True when the GGUF actually carries MoE expert tensors (dense
    FFN files like our Qwen27B/gemma4 return False despite MoE-ish
    names — checked, not assumed). Gates expert-placement variants."""
    try:
        import re as _re
        pat = _re.compile(r"(exps|expert|moe)", _re.IGNORECASE)
        for p in gguf_inspect.shard_paths(first_path):
            for n in gguf_inspect.tensor_names(p):
                if pat.search(n):
                    return True
        return False
    except Exception:
        return False


def is_moe_expert_cached(flags):
    """True when expert weights are placed on the CPU, which is the ONLY
    situation where --moe-cache-mib / --moe-cache-cpu-share do anything.
    A GPU-resident MoE (no cpu-moe/n-cpu-moe) has no host experts."""
    f = flags or {}
    return bool(f.get("cpu-moe") or f.get("n-cpu-moe"))


def _moe_cpu_ladder(n_layer):
    """--n-cpu-moe candidates as fractions of the real layer count
    (never more layers than the model has). Falls back to a fixed
    ladder only when metadata lacks block_count."""
    try:
        n = int(n_layer)
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        return sorted({max(1, int(n * f)) for f in (0.5, 0.75, 0.9)},
                      reverse=True)
    return [24, 32, 12]


def moe_cache_mib_ladder(free_gb=None):
    """GPU expert-cache sizes scaled to the headroom we actually have.
    A fixed 12 GiB cache on an 8 GiB card is an OOM, not a measurement."""
    try:
        free = float(free_gb or 0)
    except (TypeError, ValueError):
        free = 0.0
    if free > 0:
        return sorted({max(512, int(free * 1024 * f))
                       for f in (0.25, 0.5, 0.75)})
    return list(MOE_CACHE_MIB_CANDIDATES)


def moe_cache_trials(flags, free_gb=None):
    """Cache ladders to probe for this placement, or ([], []) when the
    experts are not on the CPU (probing would only measure noise)."""
    if not is_moe_expert_cached(flags):
        return [], []
    return (moe_cache_mib_ladder(free_gb),
            list(MOE_CACHE_CPU_SHARE_CANDIDATES))


_FLAGS_CACHE = {}
_HELP_CACHE = {}
_ACTIVE_BIN_DIR = None


def _resolve_bin_dir(model=None, master=None):
    """Bin dir for the model under tune. Prefers the model's llama_bin
    (file or dir), then the master machine's llama_bin, then the local
    default. This is what keeps Tune from probing a stale build (e.g.
    ~/llama.cpp/bin) while the model actually runs ~/llama.cpp/build/bin."""
    for raw in ((model or {}).get("llama_bin"),
                (master or {}).get("llama_bin"),
                ""):
        if not raw:
            continue
        p = os.path.expanduser(str(raw).strip())
        low = p.lower()
        if low.endswith(("llama-server", "llama-server.exe")):
            return os.path.dirname(p)
        return p
    return os.path.expanduser("~/llama.cpp/build/bin")


def set_tune_binary(model=None, master=None):
    """Pin the binary used for capability probes for the active tune."""
    global _ACTIVE_BIN_DIR
    _ACTIVE_BIN_DIR = _resolve_bin_dir(model, master)


def _bin_path(name, bin_dir=None):
    d = bin_dir or _ACTIVE_BIN_DIR or _resolve_bin_dir()
    p = os.path.join(d, name)
    if os.name == "nt":
        p += ".exe"
    return p


def _help_text(bin_dir=None):
    """Cached `llama-server --help` for the active build ('' if absent)."""
    import subprocess
    d = bin_dir or _ACTIVE_BIN_DIR or _resolve_bin_dir()
    if d in _HELP_CACHE:
        return _HELP_CACHE[d]
    txt = ""
    try:
        p = subprocess.run([_bin_path("llama-server", d), "--help"],
                           capture_output=True, text=True, timeout=30)
        txt = (p.stdout or "") + (p.stderr or "")
    except Exception:
        txt = ""
    _HELP_CACHE[d] = txt
    return txt


def supports_flag(flag, bin_dir=None):
    """Does this build's llama-server accept --flag? Version guard so
    exotic flags skip instead of burning a load. FAILS CLOSED (a build
    whose help can't be read is treated as not supporting the flag), and
    matches the exact token so descriptions can't create false hits."""
    key = (flag, bin_dir or _ACTIVE_BIN_DIR or "")
    if key in _FLAGS_CACHE:
        return _FLAGS_CACHE[key]
    txt = _help_text(bin_dir)
    ok = False
    if txt:
        pat = r"(?<![\w-])" + re.escape(flag) + r"(?![\w-])"
        ok = re.search(pat, txt) is not None
    _FLAGS_CACHE[key] = ok
    return ok


def supports_cache_type(value, bin_dir=None):
    """True when the build's help lists this KV cache dtype."""
    return str(value) in _help_text(bin_dir)


def has_swa(meta):
    """True when the GGUF declares sliding-window attention (any arch):
    gemma3/4 hybrid stacks carry <arch>.attention.sliding_window[_pattern].
    Name-matching the arch would miss the next SWA family; read the spec."""
    try:
        return any("sliding_window" in str(k).lower()
                   for k in (meta or {}).keys())
    except Exception:
        return False


# Minimum free VRAM per GPU for a config to count as SAFE (optimize for
# BOTH capacity and latency: a rung 2% faster with 200MB headroom is one
# background process away from OOM — reported, never saved while a safe
# alternative exists).
SAFE_MIN_FREE_GB = 0.75


def measure_headroom(servers):
    """Min free VRAM (GB) across the selected servers' GPUs, right now.
    Lightweight nvidia-smi poll (local) or agent metrics (remote)."""
    import subprocess
    q = "nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits"
    frees = []
    for name in servers or []:
        try:
            m = cfg.machines.require(name)
        except ValueError:
            continue
        import local_node as _ln
        if not _ln.is_local(m):
            try:
                for g in agent_client.metrics(m).get("gpus") or []:
                    free = float(g.get("mem_total_gb") or 0) - float(
                        g.get("mem_used_gb") or 0)
                    if free > 0:
                        frees.append(free)
            except Exception:
                pass
            continue
        try:
            if _ln.is_local(m):
                p = subprocess.run(q.split(), capture_output=True, text=True,
                                   timeout=10)
                out = p.stdout
            else:
                out = ""
            for line in (out or "").splitlines():
                line = line.strip()
                if line.replace(".", "", 1).isdigit():
                    frees.append(float(line) / 1024)
        except Exception:
            continue
    return round(min(frees), 2) if frees else -1.0


def _kv_pair_per_token(resolved_path, meta, k_type, v_type):
    """KV bytes/token for a (possibly mixed) K/V precision pair."""
    _BPT = {"q8_0": 1.0625, "q4_0": 0.5625, "f16": 2.0,
            "bf16": 2.0, "f32": 4.0, "q5_0": 0.6875, "q5_1": 0.6875}
    try:
        n_full, _, _ = gguf_inspect.block_attention_kinds(resolved_path)
    except Exception:
        n_full = 32
    kv_heads = klen = vlen = 0
    for k, v in (meta or {}).items():
        kl = str(k).lower()
        if kl.endswith("attention.head_count_kv") and isinstance(v, int):
            kv_heads = v
        if kl.endswith("attention.key_length") and isinstance(v, int):
            klen = v
        if kl.endswith("attention.value_length") and isinstance(v, int):
            vlen = v
    if not (kv_heads and klen and vlen):
        kv_heads, klen, vlen = 8, 128, 128
    return (n_full * kv_heads
            * (klen * _BPT.get(str(k_type), 1.0625)
               + vlen * _BPT.get(str(v_type), 1.0625)))


def _parse_acceptance(bench_log):
    """Draft acceptance from the bench server's slot timing lines
    (bench API timings omit it). Returns (rate, accepted, generated) or
    None. None + MTP active = suspicious (drafts never verifying)."""
    import re as _re
    last = None
    try:
        with open(bench_log, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = _re.search(
                    r"draft acceptance\s*=\s*([\d.]+)\s*\(\s*(\d+)\s*accepted\s*/\s*(\d+)\s*generated",
                    line)
                if m:
                    last = (float(m.group(1)), int(m.group(2)),
                            int(m.group(3)))
    except OSError:
        pass
    return last


def _trial_os(trial):
    """Master OS for a trial (for path resolution)."""
    try:
        import rpc_manager as _rm
        return _rm._split_servers(trial.get("servers") or [])[0].get("os", "linux")
    except Exception:
        return "linux"


def _run_trial(model_id, trial, port, label, path_map=None):
    """One load+bench cycle, SINGLE launch (tune owns its trials end to end).
    Returns (load_ok, bench_dict)."""
    import rpc_manager
    import subprocess
    import copy
    import platform as _platform
    # Trials execute generated POSIX shell scripts (bash, curl, /dev/tcp
    # probes) — Windows can't run them locally. macOS works (bash exists).
    if _platform.system() == "Windows":
        return False, {"ok": False, "error": "tuning runs locally only on Linux/macOS (POSIX shell required)"}
    tmp_id = f"{model_id}__tune_tmp"
    if _cancelled(model_id):
        return False, {"ok": False, "error": "cancelled"}
    set_progress(model_id, STAGE_PCT.get(str(label).split(" ", 1)[0]), f"trial: {label}")
    # NOTE: no history-reuse. Reused numbers once crowned a 130 tok/s
    # local-only rung as the reference inside an RPC tune (same labels,
    # different hardware) and every downstream stage inherited the
    # phantom. History CSV stays as audit-only; each rung loads fresh.
    # bench server output goes here (not DEVNULL) so dead-rung
    # failures (e.g. fa=off refusing to bind) stay diagnosable
    bench_log = _generated_path(f"bench-{tmp_id}.log")
    trial = copy.deepcopy(trial)
    if path_map:
        # point trials at local SSD copies (mapped by resolved orig path)
        for key in ("base_path", "path"):
            if trial.get(key):
                try:
                    r = path_resolver.resolve_local(trial[key], _trial_os(trial))
                    if r in path_map:
                        trial[key] = path_map[r]
                except Exception:
                    pass
        fl = trial.get("flags", {}) or {}

        def _remap(val):
            if not val:
                return val
            out = []
            for p in str(val).split(","):
                p = p.strip()
                if not p:
                    continue
                try:
                    r = path_resolver.resolve_local(p, _trial_os(trial))
                    out.append(path_map.get(r, p))
                except Exception:
                    out.append(p)
            return ",".join(out)

        for _fk in ("mmproj", "spec-draft-model", "model-draft",
                    "shard", "ple"):
            if fl.get(_fk):
                fl[_fk] = _remap(fl[_fk])
        trial["flags"] = fl
    cfg.save_model(tmp_id, {**trial, "model_id": tmp_id})
    blog = open(bench_log, "w", encoding="utf-8")
    try:
        _log(model_id, f"load {label} ...")
        servers = trial.get("servers") or []
        m, peers = rpc_manager._split_servers(servers)
        if peers:
            script = rpc_manager.generate_script(trial, servers)
            # Agent-only scripts read AGENT_TOKEN_* from swap-secrets.env.
            proc = subprocess.Popen(
                ["bash", script, str(port)],
                stdout=blog, stderr=subprocess.STDOUT,
                start_new_session=True)
        else:
            cmd = rpc_manager.build_llama_command(
                trial, servers).replace('"$PORT"', str(port))
            proc = subprocess.Popen(
                ["bash", "-c", cmd],
                stdout=blog, stderr=subprocess.STDOUT,
                start_new_session=True)
        import tune_procs
        tune_procs.track_local(model_id, proc.pid)
        try:
            up, dead_tail = False, ""
            for _ in range(150):
                if rpc_manager._port_open(m, port,
                                          __import__("local_node").is_local(m)):
                    up = True
                    break
                if proc.poll() is not None:
                    break  # exited prematurely: fail fast, keep the log
                time.sleep(2)
            if not up:
                try:
                    blog.flush()
                    with open(bench_log, encoding="utf-8",
                              errors="replace") as f:
                        dead_tail = f.read()[-400:]
                except OSError:
                    pass
                _log(model_id, f"  load FAILED: {dead_tail[-300:]}")
                return False, {"ok": False, "error": "load failed"}
            healthy, hinfo = _wait_healthy(port, timeout_s=900, proc=proc,
                                           model_id=model_id)
            if not healthy:
                tail = ""
                try:
                    blog.flush()
                    with open(bench_log, encoding="utf-8",
                              errors="replace") as f:
                        tail = f.read()[-600:]
                except OSError:
                    pass
                _log(model_id, f"  server never healthy: {hinfo}\n"
                               f"  bench log tail: {tail[-400:]}")
                return True, {"ok": False, "error": "never healthy"}
            _bench = _bench_embedding if _TUNE_MODALITY == "embedding" \
                else _bench_tps
            b = _bench(port)
            # second consecutive run: nearly free, exposes run-to-run
            # variance (single-rep gen numbers have fooled people before)
            b2 = _bench(port)
            if b.get("ok") and b2.get("ok"):
                b["tps2"] = b2["tps"]
                _avg = (b["tps"] + b2["tps"]) / 2
                b["noise"] = round(abs(b["tps"] - b2["tps"])
                                   / max(_avg, 1e-6), 4)
                b["tps"] = round(_avg, 1)
                for _k in ("eff", "pp_tps", "pp_tps_long", "score"):
                    if b.get(_k) is not None and b2.get(_k) is not None:
                        b[_k] = round((float(b[_k]) + float(b2[_k])) / 2, 1)
                b["score"] = _balanced_score(
                    b.get("tps"), b.get("pp_tps"), b.get("pp_tps_long"))
            # capacity half of the score: headroom right now, same GPUs
            b["min_free_gb"] = measure_headroom(trial.get("servers") or [])
            _temps = _temp_note()
            _acc = _parse_acceptance(bench_log)
            if _acc is not None:
                b["acceptance"] = round(_acc[0], 3)
                b["acc_n"] = f"{_acc[1]}/{_acc[2]}"
            _log(model_id, f"  -> {b}{_temps}")
            _history_log(model_id, label, b, _note_temp_c(_temps), trial)
            for pl in _parse_placement(bench_log):
                _log(model_id, f"  placement: {pl}")
            return True, b
        finally:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=15)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            tune_procs.untrack_local(proc.pid)
            try:
                blog.close()
            except Exception:
                pass
    finally:
        try:
            cfg.delete_model(tmp_id)
        except Exception:
            pass


UB_LADDER = [128, 256, 376, 512, 768, 1024, 1536, 2048]
B_LADDER = [512, 1024, 2048, 4096, 8192]
MARGIN_LADDER = [256, 512, 1024, 2048]
KV_CANDIDATES = ["q8_0", "f16", "q4_0"]
# Relative KV-precision ranking (higher = more bits / better quality).
# Used so a faster-but-lossier KV pair must clear a bigger margin before
# it is allowed to replace a higher-precision incumbent.
KV_RANK = {"q4_0": 0, "q4_1": 0, "iq4_nl": 0,
           "q5_0": 1, "q5_1": 1,
           "q8_0": 2, "f8_e4m3": 2,
           "f16": 3, "bf16": 3, "f32": 4}


def _kv_rank(k_type, v_type):
    return min(KV_RANK.get(str(k_type).lower(), 2),
               KV_RANK.get(str(v_type).lower(), 2))


def _has_native_fp8(gpus):
    """True when a selected GPU has FP8 tensor cores (Ada/Hopper+).
    f8_e4m3 KV is only a speed win there; on Ampere/Turing/Pascal it is
    neutral-to-slower, so it must not enter the ladder."""
    names = " ".join(str(g.get("name", "")) for g in (gpus or [])).upper()
    return any(k in names for k in
               ("RTX 50", "RTX 40", "L40", "L4", "H100", "H200",
                "B100", "B200", "GB200"))


def _ladder_neighbors(current, ladder):
    """Dynamic offsets around ANY live value: nearest rung below, the
    value itself, nearest rung above. Whatever the baseline number is,
    both directions get probed once — no fixed grids anywhere."""
    try:
        cur = int(current)
    except (TypeError, ValueError):
        cur = ladder[len(ladder) // 2]
    if cur in ladder:
        i = ladder.index(cur)
        lo = ladder[i - 1] if i > 0 else cur
        hi = ladder[i + 1] if i < len(ladder) - 1 else cur
    else:
        below = [x for x in ladder if x < cur]
        above = [x for x in ladder if x > cur]
        lo = below[-1] if below else cur
        hi = above[0] if above else cur
    return list(dict.fromkeys([lo, cur, hi]))  # dedupe, keep order


def _ub_neighbors(current):
    return _ladder_neighbors(current, UB_LADDER)


def _apply_variant(trial, variant):
    """Mutate a trial's flags per variant dict. Returns label string."""
    import copy
    t = copy.deepcopy(trial)
    f = t.get("flags", {}) or {}
    bits = []
    if "ctx" in variant:
        f["ctx-size"] = variant["ctx"]
        bits.append(f"ctx={variant['ctx']}")
    if "kv" in variant:
        _kv = variant["kv"]
        if isinstance(_kv, (tuple, list)):
            f["cache-type-k"], f["cache-type-v"] = _kv[0], _kv[1]
            bits.append(f"kv={_kv[0]}/{_kv[1]}")
        else:
            f["cache-type-k"] = _kv
            f["cache-type-v"] = _kv
            bits.append(f"kv={_kv}")
    if "mtp" in variant:
        if variant["mtp"] == "off":
            f.pop("spec-type", None)
            f.pop("spec-draft-n-max", None)
            f.pop("spec-draft-ngl", None)
            f.pop("spec-draft-device", None)
            bits.append("mtp=off")
        elif variant["mtp"] == "combo":
            # champion combo elsewhere: MTP + ngram-map-k4v, defaults
            f["spec-type"] = "draft-mtp,ngram-map-k4v"
            f["spec-draft-n-max"] = 2
            f.setdefault("spec-draft-ngl", 99)
            bits.append("mtp=combo")
        elif isinstance(variant["mtp"], str) and variant["mtp"].startswith("nogl-"):
            # MTP on but WITHOUT --spec-draft-ngl: draft placement falls
            # back to llama.cpp default (partial/CPU) instead of forcing
            # the whole draft stack onto GPU (suspected RAM-spill trigger)
            n = int(variant["mtp"].split("-", 1)[1] or 2)
            f["spec-type"] = "draft-mtp"
            f["spec-draft-n-max"] = n
            f.pop("spec-draft-ngl", None)
            bits.append(f"mtp=n{n}-nongl")
        else:
            f["spec-type"] = "draft-mtp"
            f["spec-draft-n-max"] = variant["mtp"]
            f.setdefault("spec-draft-ngl", 99)
            bits.append(f"mtp=n{variant['mtp']}")
    if "ubatch" in variant:
        f["ubatch-size"] = variant["ubatch"]
        bits.append(f"ub={variant['ubatch']}")
        # constraint: batch must cover ubatch (llama.cpp requires b>=ub)
        try:
            if int(f.get("batch-size", 2048)) < int(variant["ubatch"]):
                f["batch-size"] = int(variant["ubatch"])
                bits.append(f"(b bumped to {variant['ubatch']})")
        except (TypeError, ValueError):
            pass
    if "batch" in variant:
        f["batch-size"] = variant["batch"]
        bits.append(f"b={variant['batch']}")
    if "margin" in variant:
        t["fit_margin"] = variant["margin"]
        bits.append(f"margin={variant['margin']}")
    if "flash" in variant:
        f["flash-attn"] = variant["flash"]
        bits.append(f"fa={variant['flash']}")
    if "draft_device" in variant:
        # pin the MTP catch-up decode to one fast device (+8% prefill
        # measured elsewhere; gen effect unknown — measured here)
        f["spec-draft-device"] = variant["draft_device"]
        bits.append(f"dd={variant['draft_device']}")
    if variant.get("swafull"):
        # sliding-window archs (gemma3/4): full-size SWA cache. Past the
        # window a shared-prefix workload otherwise loses prompt-cache
        # reuse entirely (measured 0% vs 90% elsewhere).
        f["swa-full"] = True
        bits.append("swa=on")
    if "threads" in variant:
        f["threads"] = variant["threads"]
        bits.append(f"t={variant['threads']}")
    if "moe_cpu" in variant:
        # MoE expert-placement (layer-split alternative): keep expert
        # weights on CPU, dense/attention on GPU. For MoE-over-RPC this
        # usually beats layer-split — the token stream only crosses the
        # wire for the CPU expert hop, and VRAM stays fully busy.
        mc = variant["moe_cpu"]
        if mc == "off":
            f.pop("cpu-moe", None)
            f.pop("n-cpu-moe", None)
            bits.append("moecpu=off")
        elif mc == "all":
            f["cpu-moe"] = True
            f.pop("n-cpu-moe", None)
            bits.append("moecpu=all")
        else:
            f["n-cpu-moe"] = int(mc)
            f.pop("cpu-moe", None)
            bits.append(f"moecpu={mc}")
    if "moe_cache_mib" in variant:
        # GPU cache for hot experts whose master copy lives on the CPU.
        # Only meaningful alongside cpu-moe/n-cpu-moe (stage 5c gates it).
        mm = variant["moe_cache_mib"]
        if mm in (None, "off", 0):
            f.pop("moe-cache-mib", None)
            bits.append("moecache=off")
        else:
            f["moe-cache-mib"] = int(mm)
            bits.append(f"moecache={int(mm)}")
    if "moe_cache_cpu_share" in variant:
        # Fraction of cache misses computed by the CPU from host experts
        # instead of uploaded to the GPU once the cache is full (0..1).
        try:
            ms = float(variant["moe_cache_cpu_share"])
        except (TypeError, ValueError):
            ms = 0.0
        if ms <= 0:
            f.pop("moe-cache-cpu-share", None)
            bits.append("moeshare=0")
        else:
            f["moe-cache-cpu-share"] = round(ms, 2)
            bits.append(f"moeshare={round(ms, 2)}")
    if "split" in variant:
        # Full placement spec verbatim: {mode, device_order, policy,
        # weights} (+ optional servers reorder for peer-swap).
        sp = variant["split"]
        t["tensor_split_mode"] = sp["mode"]
        t["tensor_split"] = sp.get("weights", "")
        if sp.get("device_order"):
            t["device_order"] = sp["device_order"]
        if sp.get("policy"):
            t["device_order_policy"] = sp["policy"]
        if sp.get("servers"):
            t["servers"] = list(sp["servers"])
            bits.append("peerswap")
        if sp["mode"] == "auto":
            # ngl-order candidates reproduce the last-good shape
            # (explicit -ngl, explicit order, no fit): ensure ngl present
            f.setdefault("n-gpu-layers", 99)
        bits.append(f"split={sp.get('weights') or sp['mode']}")
    if "split2" in variant:
        # Device-SET override (stage 3c): full placement spec that also
        # REPLACES the servers list (not just reorders) — solo GPU,
        # master-only, or master+peer-subset trials. Kept separate from
        # "split" so the baseline set stays the dedupe floor.
        sp = variant["split2"]
        t["tensor_split_mode"] = sp["mode"]
        t["tensor_split"] = sp.get("weights", "")
        t["device_order"] = sp.get("device_order", "")
        t["device_order_policy"] = sp.get("policy", "vram-first")
        if sp.get("servers"):
            t["servers"] = list(sp["servers"])
        bits.append(f"devset={sp.get('device_order') or sp['mode']}")
    t["flags"] = f
    return t, " ".join(bits)


def trial_signature(trial):
    """Identity of a tuning rung. Every tuned dimension MUST be here or
    distinct rungs collapse in dedupe (a missing ctx-size silently made
    the whole context walk a no-op)."""
    f = trial.get("flags", {}) or {}
    return (str(f.get("spec-type", "")).lower(),
            str(f.get("spec-draft-n-max", "")),
            "ngl" if "spec-draft-ngl" in f else "-",
            str(f.get("spec-draft-device", "")),
            str(f.get("n-gpu-layers", "")),
            ",".join(trial.get("servers") or []),
            trial.get("tensor_split_mode", ""),
            trial.get("tensor_split", "") or "",
            trial.get("device_order", "") or "",
            trial.get("device_order_policy", ""),
            str(f.get("ubatch-size", "")),
            str(f.get("batch-size", "")),
            str(f.get("ctx-size", "")),
            str(trial.get("fit_margin", "")),
            str(f.get("cache-type-k", "")) + "/"
            + str(f.get("cache-type-v", "")),
            str(f.get("flash-attn", "")),
            str(f.get("cpu-moe", "")),
            str(f.get("n-cpu-moe", "")),
            str(f.get("moe-cache-mib", "")),
            str(f.get("moe-cache-cpu-share", "")),
            "swa" if f.get("swa-full") else "-")


# ---------------- tuning an additional config (variant) ----------------
# A variant is tuned as a full config of its own: the base model with the
# variant's overrides applied. The stock tuner runs on a scratch copy
# (hidden from listings by its __tune_tmp name) and the winner is written
# back into the variant as overrides; a Cascade variant is tuned the way a
# Cascade form is (nothing saved) and the result goes back to the form's
# variant for the user to review and Save.

# what the stock winner sets (safe defaults + _save_winner)
STOCK_VARIANT_FIELDS = ("flags", "tensor_split_mode", "tensor_split", "device_order",
                        "device_order_policy", "fit_margin", "fit_ram_allow", "expose")


def variant_job_id(model_id, label):
    """the tune job (and scratch config) id of a model's additional config"""
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in label).strip("-") or "variant"
    return f"{model_id}__tune_tmp_v_{safe}"


def _same_value(a, b):
    if a == b:
        return True
    if (a in ("on", True)) and (b in ("on", True)):
        return True
    if a is None or b is None:
        return False
    if isinstance(a, (list, dict)) or isinstance(b, (list, dict)):
        return False
    return str(a) == str(b)


CPU_PIN_FLAGS = ("cpu-mask", "C", "cpu-range", "Cr", "cpu-strict", "cpu-mask-batch", "Cb", "cpu-range-batch",
                 "Crb", "cpu-strict-batch")


def machine_cores(machine):
    """CPU cores of the machine a deployment runs on: this host's own count for the farm host, else what the
    machine page detected; 0 when unknown"""
    import local_node
    if local_node.is_local(machine):
        return os.cpu_count() or 0
    try:
        return int((machine.get("detected") or {}).get("cores") or 0)
    except (TypeError, ValueError):
        return 0


def fit_cpu_flags(flags, machine):
    """CPU settings for the machine the tune runs on, not the one a config inherited them from: threads (and batch
    threads) set to its core count, pinning masks dropped (a mask written for another box can leave cores idle or
    name cores this one lacks). Unknown core count: flags unchanged."""
    cores = machine_cores(machine)
    if cores <= 0:
        return flags
    out = {k: v for k, v in dict(flags or {}).items() if k.lstrip("-") not in CPU_PIN_FLAGS}
    out["threads"] = cores
    if "threads-batch" in out:
        out["threads-batch"] = cores
    return out


def variant_override(base, tuned, prev, fields):
    """the variant entry that turns `base` into `tuned` for the given fields: a field equal to the
    base's is inherited (None); flags keep only those that differ, and a base flag the tuned config
    dropped becomes False (not passed). Everything else in prev (label, LB, ttl, ...) stays."""
    out = dict(prev or {})
    for k in fields:
        if k == "flags":
            bf = base.get("flags") or {}
            tf = tuned.get("flags") or {}
            fl = {fk: fv for fk, fv in tf.items() if fk not in bf or not _same_value(fv, bf[fk])}
            for fk, fv in bf.items():
                if fk not in tf and fv not in (False, None, ""):
                    fl[fk] = False
            out["flags"] = fl or None
        elif k == "cascade_plan":
            out["cascade_plan"] = tuned.get("cascade_plan")
        elif k in ("servers", "device_order"):
            # always explicit: the form sends a config's machines as a list, and an empty one is no machines
            out[k] = tuned.get(k)
        elif k in tuned:
            out[k] = None if _same_value(tuned.get(k), base.get(k)) else tuned.get(k)
    return out


def _variant_entry(model, label):
    for v in (model.get("variants") or []):
        if isinstance(v, dict) and (v.get("label") or "").strip() == label:
            return v
    return None


def _start_variant_tune(model_id, label, target_tps, port, try_mtp_off, force_probe, form_model):
    import rpc_manager
    import cascade_tune
    base = form_model if form_model is not None else cfg.get_model(model_id)
    if base is None:
        raise ValueError(f"model '{model_id}' not found")
    base = dict(base, model_id=model_id)
    prev = _variant_entry(base, label)
    if prev is None:
        raise ValueError(f"additional config '{label}' not found on '{model_id}': save it first")
    merged = dict(rpc_manager._resolve_variant(base, label))
    merged.pop("_variant_label", None)
    if not merged.get("servers"):
        raise ValueError(f"'{label}': no servers selected — pick hardware for this config first")
    # the plan whose flags the tune replaces (its override-tensor rules are dropped, the user's stay)
    old_plan = prev.get("cascade_plan") or base.get("cascade_plan")
    if old_plan:
        merged["cascade_plan"] = old_plan
    job_id = variant_job_id(model_id, label)
    title = f"{model_id} ({label})"
    if cascade_tune.is_cascade_bin(merged.get("llama_bin")):
        # no form (the API, scripts): the plan is saved into the config; from the form it goes back to the card
        st = cascade_tune.start(job_id, port, force_probe, model=merged,
                                variant={"base": base, "prev": prev, "label": label,
                                         "save": form_model is None})
        return dict(st, job_id=job_id, title=title, variant=label, base_model=model_id)
    if form_model is not None and cfg.get_model(model_id) is None:
        raise ValueError(f"model '{model_id}' not found (save the form first)")
    if target_tps is None:
        try:
            _master, _peers = rpc_manager._split_servers(merged.get("servers"))
            target_tps = TARGET_TPS_LOCAL if not _peers else TARGET_TPS_RPC
        except ValueError:
            target_tps = TARGET_TPS_DEFAULT
    with _JOB_LOCK:
        if _JOBS.get(job_id, {}).get("state") == "running":
            return dict(job_status(job_id), job_id=job_id, title=title)
        port = _pick_port(port)
        _JOBS[job_id] = {"model_id": job_id, "state": "running", "log": [],
                         "target_tps": target_tps, "port": port, "started": time.time(),
                         "variant": label, "base_model": model_id, "title": title, "writeback": True,
                         # from the config editor: the result goes back into its fields, nothing saved
                         "form_base": base if form_model is not None else None,
                         "form": form_model,
                         "progress": {"pct": 1, "step": "starting", "items": {}}}
    scratch = {k: v for k, v in merged.items() if k not in ("cascade_plan", "_file")}
    scratch.pop("private", None)  # the scratch copy is internal; the base keeps its gate
    cfg.save_model(job_id, scratch)
    _log(job_id, f"tuning additional config '{label}' of {model_id} (tune port {port})")
    t = threading.Thread(target=_variant_tune_worker,
                         args=(job_id, model_id, label, target_tps, port, try_mtp_off),
                         daemon=True)
    with _JOB_LOCK:
        _JOBS[job_id]["thread"] = t
    t.start()
    return dict(job_status(job_id), job_id=job_id, title=title)


def save_variant_entry(model_id, label, entry):
    """write a tuned config's entry into the saved model (None values = inherited, left out)"""
    base = cfg.get_model(model_id)
    if base is None or _variant_entry(base, label) is None:
        raise ValueError(f"'{model_id}' or its config '{label}' was removed during the tune")
    base["variants"] = [{k: v for k, v in entry.items() if v is not None}
                        if (isinstance(v0, dict) and (v0.get("label") or "").strip() == label) else v0
                        for v0 in base["variants"]]
    cfg.save_model(model_id, base)


def _variant_tune_worker(job_id, model_id, label, target_tps, port, try_mtp_off):
    """the stock tune on the scratch copy, then its winner written back into the variant"""
    try:
        _tune_worker(job_id, target_tps, port, try_mtp_off)
        j = _job(job_id) or {}
        if not j.get("winner"):
            return
        tuned = cfg.get_model(job_id)
        form_base = j.get("form_base")
        if form_base is not None:
            # tuned from the config editor: hand the entry back for its fields, save nothing
            prev = _variant_entry(form_base, label) or {"label": label}
            new = variant_override(form_base, tuned or {}, prev, STOCK_VARIANT_FIELDS)
            with _JOB_LOCK:
                _JOBS[job_id]["winner"]["apply"] = {k: v for k, v in new.items() if v is not None}
            _log(job_id, f"result is in config '{label}' in the editor: review it, then Save")
            return
        base = cfg.get_model(model_id)
        prev = _variant_entry(base or {}, label)
        if not tuned or base is None or prev is None:
            _log(job_id, f"result NOT saved: '{model_id}' or its config '{label}' was removed during the tune")
            with _JOB_LOCK:
                _JOBS[job_id]["ok"] = False
                _JOBS[job_id]["detail"] = "the model or this config was removed during the tune: result not saved"
            return
        new = variant_override(base, tuned, prev, STOCK_VARIANT_FIELDS)
        base["variants"] = [{k: v for k, v in new.items() if v is not None}
                            if (isinstance(v0, dict) and (v0.get("label") or "").strip() == label) else v0
                            for v0 in base["variants"]]
        cfg.save_model(model_id, base)
        _log(job_id, f"winner saved into config '{label}' of {model_id}")
        try:
            import swap_manager as _sm
            _pushed = _sm.push_scripts()
            _log(job_id, f"swap scripts pushed ({len(_pushed.get('written', []))} files)")
        except Exception as e:
            _log(job_id, f"swap push failed: {e} — relaunch swap from the UI to pick up the winner")
    except Exception as e:
        _log(job_id, f"saving the winner into '{label}' failed: {e}")
        with _JOB_LOCK:
            _JOBS[job_id].update({"state": "done", "ok": False, "detail": f"saving the result failed: {e}"})
    finally:
        try:
            cfg.delete_model(job_id)
        except Exception:
            pass
        with _JOB_LOCK:
            j = _JOBS.get(job_id)
            if j is not None:
                j["state"] = "done"
                j.setdefault("ok", False)
                j.setdefault("progress", {"items": {}}).update(pct=100, step="done")


class _ExitWorker(Exception):
    """a tune stopped on purpose (cancel / target reached): the worker returns quietly"""


def _tune_worker(model_id, target_tps, port, try_mtp_off):
    import rpc_manager
    import copy

    if not _TUNE_SERIAL.acquire(blocking=False):
        with _JOB_LOCK:
            _JOBS[model_id].update({
                "state": "done", "ok": False,
                "detail": "another Tune is already running — try again "
                          "after it finishes (concurrent tunes corrupt "
                          "each other's GPU measurements)"})
        return

    def finish(state, **kw):
        with _JOB_LOCK:
            if state != "running" and _JOBS[model_id].get("writeback"):
                # a variant tune: _variant_tune_worker writes the winner into the
                # variant and only then ends the job
                _JOBS[model_id].update(kw)
                _JOBS[model_id].setdefault("progress", {"items": {}}).update(pct=99, step="saving into the config")
                return
            _JOBS[model_id].update({"state": state, **kw})
            if state != "running":
                _JOBS[model_id].setdefault("progress", {"items": {}}).update(pct=100, step=state)

    try:
        # ONE-button flow: safe defaults first (locked ctx kept,
        # MTP iff present, vram-first fit), so Tune works straight
        # from fresh form inputs.
        _log(model_id, f"tuner rev {_code_rev()} | target {target_tps} tok/s")
        try:
            import subprocess as _sp
            _br = _sp.run(["git", "-C", os.path.expanduser("~/llama.cpp"),
                           "log", "-1", "--format=%h %ad", "--date=short"],
                          capture_output=True, text=True, timeout=15)
            _log(model_id, f"llama.cpp build: "
                           f"{_br.stdout.strip() or 'unknown'}")
        except Exception:
            _log(model_id, "llama.cpp build: unknown")
        model = cfg.get_model(model_id)
        master0 = rpc_manager._split_servers(model.get("servers"))[0]
        set_tune_binary(model, master0)
        global _TUNE_MODALITY
        try:
            _mres = path_resolver.resolve_local(
                model.get("base_path") or model.get("path", ""),
                master0.get("os", "linux"))
            _mmeta = gguf_inspect.metadata(_mres) or {}
        except Exception:
            _mmeta = {}
        _TUNE_MODALITY = _model_modality(model.get("flags") or {}, _mmeta)
        _log(model_id, f"modality: {_TUNE_MODALITY}")
        d = safe_defaults(model.get("base_path") or model.get("path", ""),
                          model.get("servers"), model.get("device_order") or "",
                          master0.get("os", "linux"),
                          model.get("flags", {}) or {})
        model["tensor_split_mode"] = d["tensor_split_mode"]
        model["fit_margin"] = d["fit_margin"]
        model["fit_ram_allow"] = d["fit_ram_allow"]
        model["device_order_policy"] = d["device_order_policy"]
        flags0 = model.get("flags", {}) or {}
        flags0.update(d["flags"])
        model["flags"] = flags0
        cfg.save_model(model_id, model)
        _log(model_id, f"safe defaults applied (MTP "
                       f"{'on' if d['has_mtp'] else 'off'}, model cap {d['model_max_ctx']})")
        if _TUNE_MODALITY == "audio":
            _log(model_id, "non-generative (audio/ASR) model: decode tune "
                           "N/A — keeping safe defaults")
            finish("done", ok=True,
                   detail="non-generative model — safe defaults kept, "
                          "decode tune skipped")
            return
        # drift test: diff live config vs frozen seed BEFORE measuring.
        # HIGH-severity drift (order, numbering, mode) caused the 5→24
        # incident — surface it here, not after an hour of rungs.
        try:
            _dc = drift_check(model_id)
            if not _dc["seed"]:
                _log(model_id, "drift: no seed frozen — consider Seed button "
                               "once this config proves itself")
            for _dr in _dc["drifts"]:
                _log(model_id, f"drift [{_dr['severity']}] {_dr['key']}: "
                               f"seed={_dr['seed'][:60]} live={_dr['live'][:60]}")
            if not _dc["drifts"] and _dc["seed"]:
                _log(model_id, "drift: live matches seed — clean")
        except Exception as e:
            _log(model_id, f"drift check failed: {e}")
        model = cfg.get_model(model_id)
        flags = model.get("flags", {}) or {}
        master = rpc_manager._split_servers(model.get("servers"))[0]
        est = estimate(model.get("base_path") or model.get("path", ""),
                       model.get("servers"), model.get("device_order") or "",
                       master.get("os", "linux"),
                       (flags.get("cache-type-k") or "q8_0"),
                       flags.get("mmproj", ""))
        _log(model_id, f"math: weights {est['weights_gb']}GB + "
                       f"KV {est['kv_per_token_kb']}KB/tok, usable "
                       f"{est['usable_vram_gb']}GB; ctx LOCKED "
                       f"({flags.get('ctx-size')}), "
                       f"KV pairs tested (uniform q8/f16/q4 + k4-f16 mixes)")
        for _vn, _vi in (est.get("virt") or {}).items():
            _fl = _vi.get("cpu", "")
            _avx = _vi.get("avx")
            _log(model_id, f"virt {_vn}: {_vi.get('virt') or '?'} "
                           f"cpu={(_fl.split('  ')[0] if _fl else '?')[:40]} "
                           f"avx={'?' if _avx is None else 'yes' if _avx else 'NO (set the VM CPU type to host)'} "
                               f"rebar={_vi.get('rebar') or '?'}")
        has_mtp = bool(d.get("has_mtp"))  # file carries MTP tensors
        # exact fit verdict from llama.cpp itself (llama-fit-params):
        # per-device plan + the CLI it would emit. Ground truth next to
        # our estimate.
        _fp = _fit_print(
            model_id, model.get("base_path") or model.get("path", ""),
            ["-c", str(flags.get("ctx-size") or 32768),
             "-ctk", str(flags.get("cache-type-k") or "q8_0"),
             "-ctv", str(flags.get("cache-type-v") or "q8_0")],
            master.get("os", "linux"))
        if _fp:
            for _line in _fp.splitlines():
                _log(model_id, f"fit-print: {_line}")
        # static validation first (instant, catches bad flags/devices
        # before burning a single load)
        val = rpc_manager.validate_model(model_id)
        for issue in val.get("issues", []):
            if issue.get("level") == "error":
                finish("done", ok=False,
                       detail=f"config invalid: {issue.get('msg')}")
                _log(model_id, f"config ERROR: {issue.get('msg')}")
                return
        # SSD cache: copy once, every rung loads local (not CIFS)
        _extra_paths = [flags.get("spec-draft-model")
                        or flags.get("model-draft") or ""]
        for _pk in ("shard", "ple"):
            _extra_paths += [p.strip() for p in
                             str(flags.get(_pk) or "").split(",") if p.strip()]
        pmap = _local_file_cache(
            model_id, model.get("base_path") or model.get("path", ""),
            flags.get("mmproj", ""), *_extra_paths,
            target_os=master.get("os", "linux"))
        base = copy.deepcopy(model)
        bf = base.get("flags", {}) or {}
        # ctx starts at the user's value; stage 3d may walk it with
        # backoff (a bigger ctx must not cost >3%; a smaller one must
        # strictly improve). Nothing silently overrides the user's number.
        # ubatch keeps the hardware-aware safe default (512 on capable
        # cards); only fill when missing.
        bf.setdefault("ubatch-size", DEFAULT_UBATCH)
        bf.setdefault("batch-size", DEFAULT_BATCH)
        # CPU threads/pinning belong to the machine being tuned (stage 5d still tries fewer when CPU-bound)
        bf = fit_cpu_flags(bf, master)
        base["flags"] = bf
        locked_ctx = bf.get("ctx-size")
        locked_kv = (bf.get("cache-type-k"), bf.get("cache-type-v"))

        best = None  # (score, label, trial_dict, min_free_gb, tps)
        best_safe = None  # fastest rung with min_free >= SAFE_MIN_FREE_GB

        def _ctx_of(trial):
            try:
                return int((trial.get("flags", {}) or {}).get("ctx-size") or 0)
            except (TypeError, ValueError):
                return 0

        def consider(b, label, trial, trusted=False):
            # ranked on EFFECTIVE throughput (turn time for a representative
            # P+G request), not decode alone — best total speed at this ctx.
            # Quality tie-break: a rung with MORE context within 5% of the
            # best speed wins — "the best context/speed/KV balance" means a
            # 4% slower config holding 2x the ctx is the better model
            # (decode-only ranking picked fast-but-tiny winners before).
            nonlocal best, best_safe
            rank_speed = ((b or {}).get("score")
                          or (b or {}).get("eff")
                          or (b or {}).get("tps"))
            if rank_speed is None:
                return
            actual_tps = float((b or {}).get("tps") or 0)
            trial["_bench"] = {
                "tps": actual_tps, "score": rank_speed,
                "pp_tps": (b or {}).get("pp_tps"),
                "pp_tps_long": (b or {}).get("pp_tps_long"),
            }
            free = (b or {}).get("min_free_gb", -1.0)
            noise = float((b or {}).get("noise", 0) or 0)
            # Require a win bigger than measurement noise (floor 1.5%,
            # cap 8%) before replacing the incumbent. A KV pair with
            # lower precision than the seed must clear twice that margin,
            # so a lossy cache never wins on a noise-sized speed delta.
            margin = max(0.015, min(0.08, noise))
            f = trial.get("flags", {}) or {}
            if _kv_rank(f.get("cache-type-k", locked_kv[0]),
                        f.get("cache-type-v", locked_kv[1])) \
                    < _kv_rank(locked_kv[0], locked_kv[1]):
                margin *= 2

            def _beats(incumbent):
                if incumbent is None:
                    return True
                if rank_speed > incumbent[0] * (1.0 + margin):
                    return True
                # same speed band (<=5%) but meaningfully more context
                return (rank_speed > incumbent[0] * 0.95
                        and _ctx_of(trial) > _ctx_of(incumbent[2]))

            def _rank_against(incumbent):
                if incumbent is not None and rank_speed <= incumbent[0] \
                        and _ctx_of(trial) > _ctx_of(incumbent[2]):
                    return incumbent[0] + 0.01  # same band -> more ctx wins
                return rank_speed

            if _beats(best):
                best = (_rank_against(best), label,
                        copy.deepcopy(trial), free, actual_tps)
            if (free >= SAFE_MIN_FREE_GB or trusted) and _beats(best_safe):
                best_safe = (_rank_against(best_safe), label,
                             copy.deepcopy(trial), free, actual_tps)

        def _pick():
            """Winner: fastest SAFE rung; fastest overall only when
            nothing safe exists (flagged unsafe in the report)."""
            if best_safe is not None:
                return best_safe, True
            return best, False

        # ---- save best ----
        def _save_winner():
            (score, label, win_trial, free, tps), safe = _pick()
            win_flags = win_trial.get("flags", {}) or {}
            model = cfg.get_model(model_id)
            model["flags"] = win_flags
            model["tensor_split_mode"] = win_trial.get("tensor_split_mode", "fit")
            model["tensor_split"] = win_trial.get("tensor_split", "")
            model["device_order"] = win_trial.get("device_order", "")
            model["device_order_policy"] = win_trial.get(
                "device_order_policy", "vram-first")
            if "fit_margin" in win_trial:
                model["fit_margin"] = win_trial["fit_margin"]
            model["expose"] = win_trial.get("expose", model.get("expose", {}))
            cfg.save_model(model_id, model)
            ok = tps >= target_tps
            winner = {"ctx-size": win_flags.get("ctx-size"),
                      "score": score,
                      "pp_tps": win_trial.get("_bench", {}).get("pp_tps"),
                      "pp_tps_long": win_trial.get("_bench", {}).get("pp_tps_long"),
                      "kv": win_flags.get("cache-type-k"),
                      "mtp": win_flags.get("spec-type", "off"),
                      "mtp_n": win_flags.get("spec-draft-n-max"),
                      "split": win_trial.get("tensor_split") or win_trial.get("tensor_split_mode", "fit"),
                      "ubatch": win_flags.get("ubatch-size"),
                      "threads": win_flags.get("threads"),
                      "flash": win_flags.get("flash-attn"),
                      "moe_cpu": (win_flags.get("cpu-moe")
                                  or win_flags.get("n-cpu-moe") or "off"),
                      "moe_cache_mib": win_flags.get("moe-cache-mib"),
                      "moe_cache_cpu_share": win_flags.get("moe-cache-cpu-share"),
                      "min_free_gb": free,
                      "safe": safe,
                      "tps": tps}
            detail = ""
            if not safe:
                detail = (f"no rung kept >= {SAFE_MIN_FREE_GB}GB headroom; "
                          f"saved fastest-unsafe {tps} tok/s —verify headroom!")
            elif not ok:
                detail = f"best {tps} tok/s under target {target_tps}"
            finish("done", ok=(ok and safe), winner=winner, detail=detail)
            _log(model_id, f"WINNER {label} = {tps} tok/s "
                           f"(headroom {free}GB, "
                           f"{'SAFE' if safe else 'UNSAFE'}) — saved")
            # push winner into the swap scripts so the NEXT load serves it
            # (already-loaded instances keep serving until evicted).
            try:
                import swap_manager as _sm
                _pushed = _sm.push_scripts()
                _log(model_id, f"swap scripts pushed "
                               f"({len(_pushed.get('written', []))} files)")
            except Exception as e:
                _log(model_id, f"swap push failed: {e} — relaunch swap "
                               f"from the UI to pick up the winner")

        def _best_flags():
            # Derive every downstream star from the config that would
            # actually be SAVED (safe winner), not merely the fastest
            # overall rung — otherwise later stages inherit dimensions
            # from an OOM-adjacent trial that never becomes the winner.
            w, _ok = _pick()
            return (w[2].get("flags", {}) or {}) if w else {}

        def _winner_trial():
            """Template for composing the next probe: the current SAFE
            winner (fallback: fastest overall, then the baseline). Each
            stage then overrides only its own dimension, so previously
            won dimensions (ctx, kv, moe placement, draft-device, …)
            persist instead of reverting to the original config."""
            w, _ok = _pick()
            if w:
                return copy.deepcopy(w[2])
            return copy.deepcopy(base)

        def _best_tps():
            """Actual decode tok/s of the config that would be saved."""
            w, _ok = _pick()
            return float(w[4]) if w else 0.0

        def _best_mtp():
            f = _best_flags()
            st = str(f.get("spec-type", "")).lower()
            if "draft-mtp" in st:
                if "ngram" in st:
                    return "combo"
                try:
                    n = int(f.get("spec-draft-n-max", 1))
                except (TypeError, ValueError):
                    n = 1
                # no draft-ngl = default placement variant
                if "spec-draft-ngl" not in f:
                    return f"nogl-{n}"
                return n
            return "off"

        def _best_moe_cpu():
            """Placement of the current best trial, in stage-5b vocabulary
            ('off' | 'all' | <int n-cpu-moe>). Stage 5c replays this so the
            cache flags are measured on the winning expert placement, not
            on the original base trial (which never had cpu-moe)."""
            f = _best_flags()
            if f.get("cpu-moe"):
                return "all"
            try:
                return int(f.get("n-cpu-moe"))
            except (TypeError, ValueError):
                return "off"

        def _best_split():
            """Full placement spec of the config that would be saved."""
            w, _ok = _pick()
            if not w:
                return {"mode": "fit", "device_order": "",
                        "policy": "vram-first", "weights": ""}
            t = w[2]
            return {"mode": t.get("tensor_split_mode", "fit"),
                    "device_order": t.get("device_order", ""),
                    "policy": t.get("device_order_policy", "vram-first"),
                    "weights": t.get("tensor_split", "") or ""}

        # ---- dedupe runner: an identical config never burns a load twice.
        # Signature covers every tuned dimension; stages share it, so a
        # THOROUGH candidate equal to an already-measured LIGHT rung (or
        # to the model's own current config) skips with a log line.
        _measured = []

        _sig = trial_signature

        def _probe(stage, variant, key=None):
            if _stop():
                raise _ExitWorker()
            # Compose from the current winner, NOT the original config:
            # every probe inherits all previously-won dimensions and
            # overrides only the one this stage is testing.
            trial, label = _apply_variant(_winner_trial(), variant)
            sig = _sig(trial)
            if sig in _measured:
                _log(model_id, f"{stage} {label} ... already measured — skipped")
                return None
            _measured.append(sig)
            load_ok, b = _run_trial(
                model_id, trial, port, f"{stage} {label}", path_map=pmap)
            if load_ok and b.get("ok"):
                consider(b, f"{stage} {label}", trial)
                if key is not None:
                    _note_result(stage, key, b["tps"])
                return b.get("eff", b.get("tps"))
            return None

        # ---- stage 0: seed reference (known-good snapshot, if any) ----
        # Measured FIRST so best starts at proven speed, not at whatever
        # the live config drifted to. A drifted baseline can never again
        # cement itself: the winner must beat the seed.
        _seed = _load_seed(model_id)
        if _seed and _seed.get("servers"):
            _log(model_id, "seed reference found — measuring it first")
            _strial = copy.deepcopy(_seed)
            _strial["model_id"] = model_id
            _slabel = "seed reference"
            _ssig = _sig(_strial)
            _measured.append(_ssig)
            load_ok, b = _run_trial(model_id, _strial, port,
                                    f"stage0 {_slabel}", path_map=pmap)
            if load_ok and b.get("ok"):
                # seed is user-blessed production truth: exempt from the
                # headroom gate (it runs at 40MB free and holds 24 tok/s —
                # a heuristic must not overrule measured production).
                consider(b, f"stage0 {_slabel}", _strial, trusted=True)
                _log(model_id, f"stage0: seed {b['tps']} tok/s — "
                               f"the number to beat")
            else:
                _log(model_id, "stage0: seed failed to load "
                               "(hardware changed?) — continuing")

        # ---- priors: what won before on this arch + hardware class ----
        # orders every stage best-first (cancel-safe: partial runs bank
        # the likely winners) and records every rung's max for next time.
        # Absolute tok/s only compares within the SAME hardware: a 4B on a
        # 3080 must not outrank a 27B on a 2060. Key includes the GPUs.
        try:
            _arch0 = str((gguf_inspect.metadata(
                path_resolver.resolve_local(
                    model.get("base_path") or model.get("path", ""),
                    master.get("os", "linux"))
            ) or {}).get("general.architecture", "") or "unknown")
        except Exception:
            _arch0 = "unknown"
        _hw_key = ",".join(sorted(
            str(g.get("name") or g.get("label") or "?")
            for g in (est.get("gpus") or []))) or "cpu"
        _arch = f"{_arch0}|{_hw_key}"
        _priors = load_priors()
        _arch_priors = _priors.get(_arch, {})

        def _note_result(stage, key, tps):
            try:
                a = _priors.setdefault(_arch, {})
                s = a.setdefault(stage, {})
                if tps > float(s.get(key, 0) or 0):
                    s[key] = round(float(tps), 1)
                import json as _js
                _js.dump(_priors, open(_priors_path(), "w"))
            except Exception:
                pass

        def _order(stage, opts, keyfn):
            scored = []
            for i, o in enumerate(opts):
                v = _arch_priors.get(stage, {}).get(keyfn(o))
                scored.append((0 if v is None else 1, -(v or 0), i, o))
            scored.sort()
            return [o for _, _, _, o in scored]

        _log(model_id, f"priors[{_arch}]: "
                       f"{ {s: len(v) for s, v in _arch_priors.items()} } "
                       f"stages known")

        # ---- stage 1: baseline = CURRENT config verbatim ----
        # methodology: the model as-saved (safe-defaults only fill gaps)
        # is the number to beat AND the fallback that can never be lost:
        # best starts here, so the winner can only improve on it.
        ctx_star = locked_ctx
        trial, label = _apply_variant(base, {})
        load_ok, b = _run_trial(model_id, trial, port, f"stage1 baseline {label}", path_map=pmap)
        if not load_ok or not b.get("ok"):
            if _cancelled(model_id):
                finish("cancelled", ok=False, detail="cancelled by user; nothing saved")
                _log(model_id, "cancelled — nothing saved")
            else:
                finish("done", ok=False,
                       detail="baseline failed to load/bench; check log (likely OOM/split)")
            return
        consider(b, f"stage1 baseline {label}", trial)
        _baseline_pp = float(b.get("pp_tps") or 0)
        _measured.append(_sig(trial))  # baseline is the dedupe floor
        _log(model_id, f"stage1: baseline {b['tps']} tok/s @ "
                       f"ctx={locked_ctx} kv={locked_kv[0]}/{locked_kv[1]}")

        # ---- hardware-aware time prediction ----
        # probe peer links (cached 7d): per-load minutes ≈ weights crossing
        # the wire / slowest link. LIGHT ≈ 4 loads, THOROUGH ≈ +10.
        _by_name = {m["name"]: m for m in cfg.machines.all()}
        _links = {}
        for _nm in (model.get("servers") or []):
            _mm = _by_name.get(_nm)
            if _mm and not __import__("local_node").is_local(_mm):
                _links[_nm] = probe_link_mbps(_mm)
        _wires = [v for v in _links.values() if v]
        _min_per_load = 2.0
        if _wires:
            _slow = min(_wires)
            # ~half the weights cross the wire on a fresh load
            _min_per_load = max(
                2.0, est["weights_gb"] * 1024 * 8 * 0.5 / max(1, _slow) / 60)
        _log(model_id, f"links: {_links or 'local-only'} pcie: "
                       f"{[(g['label'], g.get('pcie') or '?') for g in est['gpus']]}")
        _log(model_id, f"est ~{_min_per_load:.0f} min/load → "
                       f"LIGHT ~{4*_min_per_load:.0f} min, "
                       f"THOROUGH ~+{10*_min_per_load:.0f} min")

        # ---- split-spec builder (shared by LIGHT plain + THOROUGH) ----
        import rpc_manager as _rm2
        _master_name = _rm2._split_servers(base.get("servers") or [])[0]["name"]
        _gpus = est["gpus"]
        _mfirst = [g for g in _gpus if g["label"].startswith(_master_name + "-")]
        _rest = [g for g in _gpus if g not in _mfirst]
        _ordered = _mfirst + _rest

        def _split_weights(mult_master=1.0, min_peer=1):
            # capacity-first (VRAM must physically hold the layers);
            # heavy/hostfirst variants additionally bias by bandwidth share
            # so fast hops hold more layers and the straggler holds fewer
            bws = [g.get("bw_gbs") or 0 for g in _ordered]
            use_bw = mult_master != 1.0 and all(bws)
            if use_bw:
                tot = sum(bws)
                w = [(b / tot) * len(_ordered) * 3 for b in bws]
                w = [x * (mult_master if g in _mfirst else 1.0)
                     for x, g in zip(w, _ordered)]
            else:
                w = [g["weight"] * (mult_master if g in _mfirst else 1.0)
                     for g in _ordered]
            scale = 18 / sum(w) if sum(w) else 1
            out = []
            for x, g in zip(w, _ordered):
                lo = min_peer if g not in _mfirst else 1
                out.append(str(max(lo, round(x * scale))))
            return ",".join(out)

        _labels = ",".join(g["label"] for g in _ordered)
        # fastest-last: peers in RPC order, then master GPUs slowest
        # first (fastest silicon last = output head + draft tail).
        _peer_labels = [g["label"] for g in _ordered
                        if not g["label"].startswith(_master_name + "-")]
        _master_by_bw = sorted(
            [g for g in _ordered
             if g["label"].startswith(_master_name + "-")],
            key=lambda g: g.get("bw_gbs") or 0)
        _flast_labels = ",".join(
            _peer_labels + [g["label"] for g in _master_by_bw])
        # peer-swap: reversed peer order renumbers the RPC devices
        # (servers list drives --rpc order, not just chip order).
        _peers = [p["name"] for p in _rm2._split_servers(
            base.get("servers") or [])[1]]
        _swap_servers = ([_master_name]
                         + list(reversed(_peers)))
        _swap_labels = ",".join(
            [g["label"] for g in _master_by_bw or _mfirst]
            + [l for _pn in reversed(_peers) for l in _peer_labels
               if l.startswith(_pn + "-")])
        _split_specs = {
            # current: the model's live placement verbatim — the floor no
            # candidate may fall below (already measured as baseline, so it
            # dedupes free; listed so reports name it explicitly)
            "current": {"mode": base.get("tensor_split_mode", "fit"),
                        "device_order": base.get("device_order", ""),
                        "policy": base.get("device_order_policy",
                                           "as-selected"),
                        "weights": base.get("tensor_split", "") or ""},
            # plain: llama.cpp defaults (ngl, explicit order, no fit) —
            # the shape of the 24 tok/s last-good launch
            "plain": {"mode": "auto",
                      "device_order": base.get("device_order", ""),
                      "policy": base.get("device_order_policy",
                                         "as-selected"),
                      "weights": ""},
            "fit": {"mode": "fit", "device_order": "",
                    "policy": "vram-first", "weights": ""},
            "math": {"mode": "split", "device_order": _labels,
                     "policy": "as-selected",
                     "weights": _split_weights(1.0)},
            "heavy": {"mode": "split", "device_order": _labels,
                      "policy": "as-selected",
                      "weights": _split_weights(2.0)},
            # host-first: master ~4x, peers starved to 1 share each —
            # fastest silicon does ~80% of layers, weak hops barely used
            "hostfirst": {"mode": "split", "device_order": _labels,
                          "policy": "as-selected",
                          "weights": _split_weights(4.0)},
            # ngl-order set (explicit -ngl, explicit order, no fit):
            # master-first, fastest-last (output head on fastest),
            # peer-swapped (renumbered RPC devices).
            "mfirst": {"mode": "auto", "device_order": _labels,
                       "policy": "as-selected", "weights": ""},
            "flast": {"mode": "auto", "device_order": _flast_labels,
                      "policy": "as-selected", "weights": ""},
            "peerswap": {"mode": "auto",
                         "device_order": _swap_labels,
                         "policy": "as-selected", "weights": "",
                         "servers": _swap_servers},
        }
        kv_star = (locked_kv[0], locked_kv[1])  # refreshed after 2b
        _log(model_id, f"split candidates: math={_split_specs['math']['weights']} "
                       f"heavy={_split_specs['heavy']['weights']} "
                       f"hostfirst={_split_specs['hostfirst']['weights']}")

        def _stop():
            if _cancelled(model_id):
                finish("cancelled", ok=False,
                       detail="cancelled by user; nothing saved")
                _log(model_id, "cancelled — nothing saved")
                return True
            return False

        # ---- LIGHT PASS (dynamic: from the model's live config) ----
        # mtp-2 → plain order → ub neighbor. Variants equal to the current
        # config dedupe automatically (already measured as baseline).
        # If LIGHT hits target SAFE: save, done. Else THOROUGH digs deeper.
        _cur_ub = base.get("flags", {}).get("ubatch-size", 256)
        _ubs = _ub_neighbors(_cur_ub)
        _light_ub = _ubs[-1] if len(_ubs) > 1 else _ubs[0]
        if has_mtp:
            _probe("light", {"mtp": 2}, key="mtp=2")
        else:
            _log(model_id, "light: no MTP tensors in file — skipped")
        _probe("light", {"mtp": _best_mtp(), "split": _split_specs["plain"],
                         "kv": kv_star}, key="split=plain")
        _probe("light", {"mtp": _best_mtp(), "split": _best_split(),
                         "kv": kv_star, "ubatch": _light_ub},
               key=f"ub={_light_ub}")
        _log(model_id, f"light pass done: best {best[4] if best else 0} tok/s "
                       f"({best[1]}) vs target {target_tps}")
        if best_safe is not None and best_safe[4] >= target_tps:
            _win_pp = float((best_safe[2].get("_bench") or {}).get("pp_tps") or 0)
            if _baseline_pp <= 0 or _win_pp >= _baseline_pp * 0.95:
                _log(model_id, "light pass hit target SAFE and PP held — saving, done")
                _save_winner()
                return
            _log(model_id, "light hit target decode but PP regressed — THOROUGH")

        _log(model_id, "light fell short — THOROUGH pass")

        # ---- THOROUGH: MTP numerics around the LIVE n-max ----
        # dynamic offsets (not a fixed set): current ±1 clamped to 1..4,
        # plus no-draft-ngl at current n and the MTP+ngram combo.
        # Duplicates of LIGHT/baseline dedupe automatically.
        _cur_n = 2
        try:
            _cur_n = int(base.get("flags", {}).get("spec-draft-n-max", 2))
        except (TypeError, ValueError):
            _cur_n = 2
        _n_opts = []
        if has_mtp:
            for _n in (_cur_n - 1, _cur_n, _cur_n + 1):
                if 1 <= _n <= 4:
                    _n_opts.append(_n)
            _n_opts.append(f"nogl-{min(4, max(1, _cur_n))}")
            _n_opts.append("combo")
        for opt in _order("mtp", _n_opts, keyfn=lambda o: f"mtp={o}"):
            _probe("stage2", {"mtp": opt}, key=f"mtp={opt}")
        mtp_star = _best_mtp()
        _log(model_id, f"stage2: mtp={mtp_star} fastest so far ({best[4] if best else 0} tok/s)")

        # ---- stage 2c: draft-device pin (only if MTP won) ----
        # --spec-draft-device <fastest master GPU>: keeps the per-ubatch
        # catch-up decode off the slow hops. Carries current best KV.
        _bf = _best_flags()
        kv_star = (_bf.get("cache-type-k", "q8_0"),
                   _bf.get("cache-type-v", "q8_0"))
        if str(_bf.get("spec-type", "")).lower() != "off" \
                and "draft-mtp" in str(_bf.get("spec-type", "")) \
                and supports_flag("--spec-draft-device"):
            import rpc_manager as _rm3
            _m3 = _rm3._split_servers(base.get("servers") or [])[0]
            _mgpus = [d.strip() for d in (_m3.get("gpu", "") or "").split(",")
                      if d.strip()]
            if _mgpus:
                _probe("stage2c", {"mtp": mtp_star, "kv": kv_star,
                                   "draft_device": _mgpus[0]},
                       key=f"draft-device={_mgpus[0]}")
                _log(model_id, f"stage2c: draft-device fastest so far "
                               f"({best[4] if best else 0} tok/s)")

        # ---- stage 2b: KV-cache pairs (uniform + mixed) ----
        # KV precision moves BOTH memory and speed (and MTP acceptance).
        # Uniform (q8/f16/q4) plus mixed k/v probes: mismatched pairs can
        # hit a kernel-fallback pit (13x prefill collapse seen elsewhere),
        # so a collapse here is a measurement, not a bug. Each candidate
        # math-gated (skip what can't fit); identical-to-current deduped
        # by _probe automatically.
        if True:
            try:
                _tgt = master.get("os", "linux")
                _res = path_resolver.resolve_local(
                    base.get("base_path") or base.get("path", ""), _tgt)
                _meta = gguf_inspect.metadata(_res)
                _fixed = ((est["weights_gb"] + est["mmproj_gb"]
                           + est["ssm_gb"]) * 1024**3
                          + est["weights_gb"] * 1024**3 * 0.06)
                _usable = est["usable_vram_gb"] * 1024**3
                _ck = str((_best_flags().get("cache-type-k")
                           or "q8_0")).lower()
                _cv = str((_best_flags().get("cache-type-v")
                           or "q8_0")).lower()
                _win_ctx = int(_best_flags().get("ctx-size") or ctx_star or 0)
                _pairs = [(_ck, _cv), ("q8_0", "q8_0"), ("f16", "f16"),
                          ("q4_0", "q4_0"), ("q8_0", "f16"),
                          ("q4_0", "f16"), ("f16", "q8_0"),
                          ("q8_0", "q4_0"), ("bf16", "bf16")]
                if _has_native_fp8(est.get("gpus")) \
                        and supports_cache_type("f8_e4m3"):
                    _pairs += [("f8_e4m3", "f8_e4m3"), ("f8_e4m3", "f16")]
                for _kp, _vp in _order(
                        "kv", list(dict.fromkeys(_pairs)),
                        keyfn=lambda p: f"kv={p[0]}/{p[1]}"):
                    _per = _kv_pair_per_token(_res, _meta, _kp, _vp)
                    _need = _fixed + _per * _win_ctx
                    if _need > _usable:
                        _log(model_id, f"stage2b: kv={_kp}/{_vp} needs "
                                       f"{_need/1024**3:.1f}GB > usable "
                                       f"{est['usable_vram_gb']}GB — skipped")
                        continue
                    _probe("stage2b", {"mtp": mtp_star,
                                       "kv": (_kp, _vp)},
                           key=f"kv={_kp}/{_vp}")
            except Exception as e:
                _log(model_id, f"stage2b: skipped ({e})")

        # ---- stage 3: forced tensor-split (THOROUGH; plain already ran
        # in LIGHT) ----
        # fit vs math integers vs master-heavy vs host-first.
        kv_star = (_best_flags().get("cache-type-k", "q8_0"),
                   _best_flags().get("cache-type-v", "q8_0"))
        _fit_specs = {k: v for k, v in _split_specs.items() if k != "plain"}
        for _sname, spec in _order(
                "split", list(_fit_specs.items()),
                keyfn=lambda item: f"split={item[0]}"):
            _probe("stage3", {"mtp": mtp_star, "split": spec, "kv": kv_star},
                   key=f"split={_sname}")
        split_star = _best_split()
        _log(model_id, f"stage3: split="
                       f"{split_star['weights'] or split_star['mode']} "
                       f"fastest so far ({best[4] if best else 0} tok/s)")

        # ---- stage 3b: fit-margin neighbors (fit mode only) ----
        # margin only steers the fitter; under plain/split modes it is
        # inert, so the stage self-skips there. Dynamic around live value.
        if split_star.get("mode") == "fit":
            _cur_m = _winner_trial().get("fit_margin", 1024)
            try:
                _cur_m = int(_cur_m)
            except (TypeError, ValueError):
                _cur_m = 1024
            for _mg in _order("margin", _ladder_neighbors(_cur_m, MARGIN_LADDER),
                               keyfn=lambda m: f"margin={m}"):
                _probe("stage3b", {"mtp": mtp_star, "split": split_star,
                                   "kv": kv_star, "margin": _mg},
                       key=f"margin={_mg}")
        else:
            _log(model_id, "stage3b: margin N/A outside fit mode — skipped")

        # ---- stage 3c: DEVICE-SET hill climb (with backoff) ----
        # The form's hardware selection is a starting point, not gospel:
        # solo master GPUs, master-only, master+peer subsets, and the full
        # set all get measured. Order (priors + bandwidth):
        #   1. solo rungs per master GPU (which chip alone is fastest?)
        #   2. master-only (all local GPUs, peers idle)
        #   3. every proper subset: master + peers, largest first
        #   4. full set (= the form's selection; dedupes vs baseline)
        # BACKOFF: subsets are tried biggest-first from the full set;
        # a dropping step (full -> full-minus-one) that doesn't beat the
        # incumbent stops the climb (removing a hop can only shed more
        # capacity once the straggler is gone — don't burn loads proving it
        # again per subset).
        _dev_stop = False
        if len(_mfirst) > 1 or _peers:
            # solo master GPUs: is one chip enough? (single-box configs
            # often beat split-over-RPC on speed). Solos are INDEPENDENT
            # alternatives, so a weak first chip must not abort the rest —
            # try them fastest-bandwidth first, then stop only when the
            # master-only/subset climb backs off.
            _solos = sorted(_mfirst, key=lambda g: -(g.get("bw_gbs") or 0))
            for g in _order("devset", _solos,
                            keyfn=lambda x: f"devset=solo-{x['label']}"):
                _probe("stage3c", {"mtp": mtp_star, "split": split_star,
                                   "kv": kv_star,
                                   "split2": {"mode": "fit",
                                              "device_order": g["label"],
                                              "policy": "vram-first",
                                              "weights": "",
                                              "servers": [_master_name]}},
                       key=f"devset=solo-{g['label']}")
            if len(_mfirst) > 1:
                _tps_before = _best_tps()
                _mo_labels = ",".join(g["label"] for g in _mfirst)
                _cand = _probe("stage3c",
                       {"mtp": mtp_star, "split": split_star, "kv": kv_star,
                        "split2": {"mode": "fit", "device_order": _mo_labels,
                                   "policy": "vram-first", "weights": "",
                                   "servers": [_master_name]}},
                       key="devset=master-only")
                if _cand is None or _cand <= _tps_before:
                    _dev_stop = True
                    _log(model_id, "stage3c: master-only rung did not "
                                   "improve — backoff, skipping subsets")
            # subset ladder: shrink the full set one peer at a time
            # (slowest removed first). BACKOFF: the first shrink that
            # doesn't beat the incumbent ends the walk — going smaller
            # only sheds more capacity after that.
            if _peers and not _dev_stop:
                for k in range(len(_peers), 0, -1):
                    if k == len(_peers):
                        continue  # full set = baseline, already measured
                    if _dev_stop:
                        break
                    _tps_before = _best_tps()
                    sub = _peers[:k]
                    sub_labels = ",".join(
                        [l for _pn in sub for l in _peer_labels
                         if l.startswith(_pn + "-")])
                    _cand = _probe("stage3c",
                           {"mtp": mtp_star, "split": split_star,
                            "kv": kv_star,
                            "split2": {"mode": split_star.get("mode", "fit"),
                                       "device_order": sub_labels,
                                       "policy": "vram-first",
                                       "weights": "",
                                       "servers": [_master_name] + sub}},
                           key=f"devset=m+{k}peers")
                    if _cand is None or _cand <= _tps_before:
                        _dev_stop = True
                        _log(model_id, f"stage3c: m+{k}peers did not "
                                       f"improve — backoff, device-set "
                                       f"climb done")
        else:
            _log(model_id, "stage3c: single GPU local — device-set N/A")

        # ---- stage 3d: CONTEXT-LENGTH balance walk (with backoff) ----
        # ctx was LOCKED at baseline (the user's number); once speed is
        # known we test whether MORE ctx is affordable at ~the same speed
        # (quality up) or whether LESS ctx buys a real speed win (only a
        # strict improvement moves down — a faster-but-tinier config is a
        # regression unless it clearly beats the incumbent).
        # BACKOFF: one non-improving step per direction ends that direction.
        if locked_ctx:
            _ctx_up_stop = _ctx_dn_stop = False
            _up = _dn = locked_ctx
            # Compare each ctx step against the speed of the PREVIOUS step
            # in the same direction (not the global best, which the old
            # code compared against itself and so never stopped).
            _up_speed = _dn_speed = _best_tps()
            for _i in range(2):  # max 2 walk steps per direction
                if not _ctx_up_stop:
                    _nxt = next((c for c in CTX_LADDER if c > _up
                                 and c <= est["model_max_ctx"]), None)
                    if _nxt is None:
                        _ctx_up_stop = True
                    else:
                        _cand = _probe("stage3d", {"ctx": _nxt},
                                       key=f"ctx={_nxt}")
                        if _cand is None or _cand < _up_speed * 0.97:
                            # bigger ctx cost >3% speed: stop walking up
                            # (monotone-ish: next rung only costs more)
                            _ctx_up_stop = True
                        else:
                            _up = _nxt
                            _up_speed = _cand
                if not _ctx_dn_stop:
                    _nxt = next((c for c in reversed(CTX_LADDER)
                                 if c < _dn), None)
                    if _nxt is None:
                        _ctx_dn_stop = True
                    else:
                        _cand = _probe("stage3d", {"ctx": _nxt},
                                       key=f"ctx={_nxt}")
                        if _cand is None or _cand <= _dn_speed:
                            # down-step didn't STRICTLY improve: quality
                            # regression for nothing — stop and revert
                            _ctx_dn_stop = True
                        else:
                            _dn = _nxt
                            _dn_speed = _cand
                if _ctx_up_stop and _ctx_dn_stop:
                    break
            _log(model_id, f"stage3d: ctx walk done "
                           f"(up_stop={_ctx_up_stop} dn_stop={_ctx_dn_stop})")

        # ---- stage 4: ubatch neighbors of the WINNING value ----
        # dynamic, not a fixed grid: current ± nearest ladder rungs.
        _win_ub0 = _best_flags().get("ubatch-size") \
            or base.get("flags", {}).get("ubatch-size", DEFAULT_UBATCH)
        for ub in _order("ub", _ub_neighbors(_win_ub0),
                keyfn=lambda u: f"ub={u}"):
            _probe("stage4", {"mtp": mtp_star, "split": split_star,
                              "kv": kv_star, "ubatch": ub},
                   key=f"ub={ub}")
        ub_star = int(_best_flags().get("ubatch-size", DEFAULT_UBATCH)
                      or DEFAULT_UBATCH)
        _log(model_id, f"stage4: ubatch={ub_star} fastest so far ({best[4] if best else 0} tok/s)")

        # ---- stage 4b: batch neighbors of the WINNING value ----
        # dynamic offsets like ubatch; constrained to batch >= ub_star
        # (llama.cpp requires b>=ub — smaller candidates drop out here).
        _win_b0 = _best_flags().get("batch-size") \
            or base.get("flags", {}).get("batch-size", DEFAULT_BATCH)
        for _b in _order("batch", [b for b in _ladder_neighbors(
                _win_b0, B_LADDER)
                if b >= ub_star], keyfn=lambda b: f"b={b}"):
            _probe("stage4b", {"mtp": mtp_star, "split": split_star,
                               "kv": kv_star, "ubatch": ub_star,
                               "batch": _b},
                   key=f"b={_b}")

        # ---- stage 4c: prefill-oriented batch/ubatch combinations ----
        # ubatch and batch interact: the one-dimensional walks above can
        # miss the pair that maximizes long-prompt prefill. Probe a small
        # deduped grid with the winning split/KV/MTP held fixed.
        if _TUNE_MODALITY != "embedding":
            _pp_combos = [(256, 4096), (512, 4096), (1024, 4096),
                          (512, 8192), (1024, 8192), (2048, 8192)]
            for _ub, _bb in _order("pp", _pp_combos,
                                   keyfn=lambda x: f"pp={x[0]}/{x[1]}"):
                _probe("stage4c",
                       {"mtp": mtp_star, "split": split_star, "kv": kv_star,
                        "ubatch": _ub, "batch": _bb},
                       key=f"pp={_ub}/{_bb}")
            _ppf = _best_flags()
            _log(model_id, f"stage4c: prefill grid best ub={_ppf.get('ubatch-size')} "
                           f"batch={_ppf.get('batch-size')} "
                           f"decode={_best_tps()} tok/s "
                           f"score={best[0] if best else 0}")
        else:
            _log(model_id, "stage4c: prefill grid N/A for embedding model")

        # ---- stage 5: SWA rung for sliding-window archs (any family
        # declaring it in metadata). Flash-attn stays ON and threads stay
        # as configured for GPU-resident models (both all downside there).
        _n_layer = 0
        _meta5 = {}
        try:
            _res5 = path_resolver.resolve_local(
                base.get("base_path") or base.get("path", ""),
                master.get("os", "linux"))
            _moe = has_moe_tensors(_res5)
            _meta5 = gguf_inspect.metadata(_res5) or {}
            for _k5, _v5 in _meta5.items():
                if str(_k5).lower().endswith("block_count") \
                        and isinstance(_v5, int) and _v5 > 0:
                    _n_layer = _v5
                    break
        except Exception:
            _moe = False
        _log(model_id, f"moe expert tensors: {'yes' if _moe else 'no'} "
                       f"(layers={_n_layer or '?'}) "
                       f"{'(expert-placement N/A — dense FFN)' if not _moe else ''}")
        # ---- stage 5b: MoE expert placement (layer-split alternative) ----
        # MoE models with RAM in the device list: keeping expert weights
        # on CPU (--n-cpu-moe / --cpu-moe) usually beats layer-split over
        # RPC — only the expert hop crosses the wire, and VRAM stays
        # fully busy. Ladder: fractions of the model's real layer count.
        if _moe and _best_tps() < target_tps:
            if supports_flag("--n-cpu-moe"):
                for _nc in _order("moecpu", _moe_cpu_ladder(_n_layer),
                                  keyfn=lambda n: f"moecpu={n}"):
                    _probe("stage5b", {"mtp": mtp_star, "split": split_star,
                                       "kv": kv_star, "ubatch": ub_star,
                                       "moe_cpu": _nc},
                           key=f"moecpu={_nc}")
                    if _stop():
                        break
                if _best_tps() < target_tps and supports_flag("--cpu-moe"):
                    _probe("stage5b", {"mtp": mtp_star, "split": split_star,
                                       "kv": kv_star, "ubatch": ub_star,
                                       "moe_cpu": "all"},
                           key="moecpu=all")
            else:
                _log(model_id, "stage5b: build lacks --n-cpu-moe — skipped")

        # ---- stage 5c: MoE expert cache (moe-cache-mib / cpu-share) ----
        # The two cache flags only engage when expert weights are on the
        # CPU. Gate on the WINNING placement from stage 5b, not merely on
        # "file has MoE tensors": a GPU-resident MoE has no host experts,
        # so probing the cache there would only measure noise.
        _moe_place = _best_moe_cpu() if _moe else "off"
        _free_for_cache = sum(float(g.get("free_gb") or 0)
                              for g in (est.get("gpus") or []))
        _moe_mibs, _moe_shares = moe_cache_trials(_best_flags(),
                                                  free_gb=_free_for_cache)
        if _moe and not _moe_mibs:
            _log(model_id, "stage5c: experts GPU-resident (no cpu-moe) — "
                           "MoE cache flags not applicable")
        elif _moe and _best_tps() < target_tps:
            _mib_star = None
            if supports_flag("--moe-cache-mib"):
                for _mib in _order("moecache", _moe_mibs,
                                   keyfn=lambda n: f"moecache={n}"):
                    _probe("stage5c", {"mtp": mtp_star, "split": split_star,
                                       "kv": kv_star, "ubatch": ub_star,
                                       "moe_cpu": _moe_place,
                                       "moe_cache_mib": _mib},
                           key=f"moecache={_mib}")
                    if _stop():
                        break
                _mib_star = _best_flags().get("moe-cache-mib")
            else:
                _log(model_id, "stage5c: build lacks --moe-cache-mib — skipped")
            if _moe_shares and _best_tps() < target_tps \
                    and supports_flag("--moe-cache-cpu-share"):
                # Base the share ladder on the MiB value that actually won;
                # if no cache rung beat the placement-only best, fall back
                # to the largest tested cache so the share is still probed
                # on a realistic cache size.
                if _mib_star is None:
                    _mib_star = _moe_mibs[-1]
                for _share in _order("moeshare", _moe_shares,
                                     keyfn=lambda s: f"moeshare={s}"):
                    _probe("stage5c", {"mtp": mtp_star, "split": split_star,
                                       "kv": kv_star, "ubatch": ub_star,
                                       "moe_cpu": _moe_place,
                                       "moe_cache_mib": _mib_star,
                                       "moe_cache_cpu_share": _share},
                           key=f"moeshare={_share}")
                    if _stop():
                        break
            elif _moe_shares and not supports_flag("--moe-cache-cpu-share"):
                _log(model_id, "stage5c: build lacks --moe-cache-cpu-share — skipped")

        # ---- stage 5d: threads when decoding is CPU-bound ----
        # Threads are noise for a GPU-resident model, but when experts are
        # on the CPU (or the model runs --n-gpu-layers 0) they dominate.
        _wf = _best_flags()
        _cpu_bound = (is_moe_expert_cached(_wf)
                      or _wf.get("n-gpu-layers") == 0)
        if _cpu_bound:
            _cores = int((master.get("detected") or {}).get("cores")
                         or os.cpu_count() or 4)
            _tc = sorted({max(1, _cores), max(1, _cores * 3 // 4),
                          max(1, _cores // 2)}, reverse=True)
            for _t in _order("threads", _tc, keyfn=lambda t: f"threads={t}"):
                _probe("stage5d", {"threads": _t}, key=f"threads={_t}")
                if _stop():
                    break
            _log(model_id, f"stage5d: threads tuned for CPU-bound decode "
                           f"({_cores} cores)")

        if _best_tps() < target_tps:
            # sliding-window archs (any family declaring it in metadata):
            # full-size SWA cache rung
            try:
                _meta = (gguf_inspect.metadata(
                    path_resolver.resolve_local(
                        base.get("base_path") or base.get("path", ""),
                        master.get("os", "linux"))
                ) or {})
            except Exception:
                _meta = {}
            if has_swa(_meta):
                _probe("stage5", {"mtp": mtp_star, "split": split_star,
                                  "kv": kv_star, "ubatch": ub_star,
                                  "swafull": True},
                       key="swa=on")

        # ---- save best (falls back to the live config: Tune can only
        # improve on what you had, never lose it) ----
        _save_winner()
    except _ExitWorker:
        return
    except Exception as e:
        finish("failed", ok=False, detail=str(e)[:500])
        _log(model_id, f"ERROR {e}")
    finally:
        _TUNE_MODALITY = "text"
        try:
            _TUNE_SERIAL.release()
        except RuntimeError:
            pass

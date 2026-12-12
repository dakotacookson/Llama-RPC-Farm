"""Unit tests for tuner._pick_port: bench ports must skip running tunes
and anything already listening, so two concurrent tunes never share a
port (benches would measure the wrong server).
"""
import socket

import tuner


def test_pick_port_free_returns_wanted():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    tuner._JOBS.clear()
    assert tuner._pick_port(free) == free


def test_pick_port_skips_listening():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        busy = s.getsockname()[1]
        s.listen(1)
        tuner._JOBS.clear()
        got = tuner._pick_port(busy)
        assert got != busy


def test_pick_port_skips_running_tune_ports():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    tuner._JOBS.clear()
    tuner._JOBS["m1"] = {"state": "running", "port": free}
    try:
        assert tuner._pick_port(free) != free
    finally:
        tuner._JOBS.clear()


def test_pick_port_ignores_idle_tune_ports():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    tuner._JOBS.clear()
    tuner._JOBS["m1"] = {"state": "idle", "port": free}
    try:
        assert tuner._pick_port(free) == free
    finally:
        tuner._JOBS.clear()


def test_cancel_tune_unknown_model():
    res = tuner.cancel_tune("no-such-model")
    assert res["cancelled"] is False


def test_moe_cache_helpers_gate_on_cpu_experts():
    """The two cache flags are meaningless for GPU-resident MoE: the
    tuner must only probe them when expert weights are on the CPU."""
    assert tuner.is_moe_expert_cached({"cpu-moe": True})
    assert tuner.is_moe_expert_cached({"n-cpu-moe": 12})
    assert not tuner.is_moe_expert_cached({})
    assert not tuner.is_moe_expert_cached({"n-gpu-layers": 99})
    assert tuner.moe_cache_trials({}) == ([], [])
    assert tuner.moe_cache_trials({"n-gpu-layers": 99}) == ([], [])


def test_moe_cache_trials_returns_ladders_for_cpu_experts():
    mibs, shares = tuner.moe_cache_trials({"n-cpu-moe": 12})
    assert mibs == tuner.MOE_CACHE_MIB_CANDIDATES
    assert shares == tuner.MOE_CACHE_CPU_SHARE_CANDIDATES


def test_moe_cache_ladders_sane():
    assert tuner.MOE_CACHE_MIB_CANDIDATES == sorted(tuner.MOE_CACHE_MIB_CANDIDATES)
    assert all(n > 0 for n in tuner.MOE_CACHE_MIB_CANDIDATES)
    assert all(0.0 <= s <= 1.0 for s in tuner.MOE_CACHE_CPU_SHARE_CANDIDATES)
    assert 0.0 in tuner.MOE_CACHE_CPU_SHARE_CANDIDATES


def test_trial_signature_includes_ctx_and_moe_placement():
    """Regression: ctx-size must be part of the signature or every ctx
    rung dedupes against the baseline and the walk never runs."""
    a = {"flags": {"ctx-size": 4096, "cache-type-k": "q8_0"}, "servers": ["a"]}
    b = {"flags": {"ctx-size": 8192, "cache-type-k": "q8_0"}, "servers": ["a"]}
    assert tuner.trial_signature(a) != tuner.trial_signature(b)
    c = {"flags": {"cpu-moe": True}, "servers": ["a"]}
    d = {"flags": {"n-cpu-moe": 12}, "servers": ["a"]}
    assert tuner.trial_signature(c) != tuner.trial_signature(d)
    e = {"flags": {"moe-cache-mib": 4096}, "servers": ["a"]}
    f = {"flags": {"moe-cache-mib": 8192}, "servers": ["a"]}
    assert tuner.trial_signature(e) != tuner.trial_signature(f)


def test_moe_cpu_ladder_derives_from_layer_count():
    assert tuner._moe_cpu_ladder(0) == [24, 32, 12]  # metadata fallback
    got = tuner._moe_cpu_ladder(40)
    assert got == sorted(got, reverse=True)
    assert all(1 <= n <= 40 for n in got)
    assert max(got) == int(40 * 0.9)


def test_moe_cache_mib_ladder_scales_to_headroom():
    assert tuner.moe_cache_mib_ladder(0) == tuner.MOE_CACHE_MIB_CANDIDATES
    scaled = tuner.moe_cache_mib_ladder(32)
    assert scaled == sorted(scaled)
    assert all(n >= 512 for n in scaled)
    # a 4 GB card must not be offered a >4 GB cache
    assert max(tuner.moe_cache_mib_ladder(4)) <= 4 * 1024


def test_moe_cache_trials_scales_with_free_vram():
    mibs, shares = tuner.moe_cache_trials({"n-cpu-moe": 8}, free_gb=32)
    assert mibs == tuner.moe_cache_mib_ladder(32)
    assert shares == tuner.MOE_CACHE_CPU_SHARE_CANDIDATES


def test_model_modality_detection():
    assert tuner._model_modality({"embeddings": True}, {}) == "embedding"
    assert tuner._model_modality(
        {}, {"general.architecture": "whisper"}) == "audio"
    assert tuner._model_modality(
        {}, {"general.architecture": "qwen3"}) == "text"


def test_kv_rank_orders_precision():
    assert tuner._kv_rank("q4_0", "q4_0") < tuner._kv_rank("q8_0", "q8_0")
    assert tuner._kv_rank("q8_0", "q8_0") < tuner._kv_rank("f16", "f16")
    # min() over the pair: a lossy side makes the pair lossy
    assert tuner._kv_rank("f16", "q4_0") == tuner._kv_rank("q4_0", "q4_0")


def test_resolve_bin_dir_accepts_file_or_dir():
    assert tuner._resolve_bin_dir(
        {"llama_bin": "/x/build/bin/llama-server"}) == "/x/build/bin"
    assert tuner._resolve_bin_dir({"llama_bin": "/x/build/bin"}) == "/x/build/bin"
    assert tuner._resolve_bin_dir({}, {"llama_bin": "/y/bin"}) == "/y/bin"


def test_supports_flag_exact_match_and_fail_closed(tmp_path):
    tuner._FLAGS_CACHE.clear()
    tuner._HELP_CACHE.clear()
    exe = tmp_path / "llama-server"
    exe.write_text("#!/bin/sh\necho '--moe-cache-mib N'\n"
                   "echo '--load-mode MODE'\n")
    exe.chmod(0o755)
    assert tuner.supports_flag("--moe-cache-mib", bin_dir=str(tmp_path))
    # exact token, not a prefix of a longer flag
    assert not tuner.supports_flag("--moe", bin_dir=str(tmp_path))
    # unknown/unreadable build fails closed
    assert not tuner.supports_flag("--moe-cache-mib",
                                   bin_dir=str(tmp_path / "missing"))


def test_balanced_score_rewards_both_decode_and_prefill():
    # decode-only is not enough; PP-only is not enough
    assert tuner._balanced_score(20, 1000) == 141.42
    assert tuner._balanced_score(40, 500) == 141.42
    assert tuner._balanced_score(40, 0) == 40.0
    assert tuner._balanced_score(40, 1000, 4000) > tuner._balanced_score(40, 1000)


def test_history_log_includes_pp_and_score(tmp_path, monkeypatch):
    monkeypatch.setattr(tuner, "_generated_dir", lambda: str(tmp_path))
    tuner._history_log("m", "rung", {
        "ok": True, "tps": 20, "pp_tps": 1000, "pp_tps_long": 800,
        "score": 141.4, "tokens": 64, "measured": "server",
    })
    text = (tmp_path / "tune-history.csv").read_text()
    assert "pp_tps" in text
    assert "141.4" in text


def test_avx_is_read_from_the_whole_flags_list():
    import tuner
    flags = ("fpu vme de pse tsc msr pae mce cx8 apic sep mtrr pge mca cmov pat pse36 clflush mmx fxsr sse sse2 ht "
             "syscall nx mmxext fxsr_opt pdpe1gb rdtscp lm constant_tsc rep_good nopl xtopology cpuid extd_apicid "
             "tsc_known_freq pni pclmulqdq ssse3 fma cx16 sse4_1 sse4_2 x2apic movbe popcnt aes xsave avx f16c avx2")
    assert tuner.has_avx(flags)
    assert not tuner.has_avx("fpu vme sse sse2 avx512f")
    assert not tuner.has_avx("")


def test_ssd_copy_stops_on_cancel_and_leaves_nothing(tmp_path, monkeypatch):
    import tuner
    src = tmp_path / "m.gguf"
    src.write_bytes(b"x" * 1000)
    dest = str(tmp_path / "cache-m.gguf")
    assert tuner._copy_cancellable("m", str(src), dest, chunk=100)
    assert open(dest, "rb").read() == src.read_bytes()
    calls = iter([False, False, True])
    monkeypatch.setattr(tuner, "_cancelled", lambda mid: next(calls))
    dest2 = str(tmp_path / "cache-m2.gguf")
    assert not tuner._copy_cancellable("m", str(src), dest2, chunk=100)
    assert not (tmp_path / "cache-m2.gguf").exists()
    assert not (tmp_path / "cache-m2.gguf.part").exists()

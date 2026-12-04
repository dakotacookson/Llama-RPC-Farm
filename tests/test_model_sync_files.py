"""model_sync must carry every shard + --ple table, not just the base file."""
import model_sync


def test_model_files_expands_all_shards_and_ple_table():
    base = "store://llm-models/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
    files = model_sync.model_files(base, {
        "flags": {"ple": "store://llm-models/engram/Qwen4-35B-A3B-engram-Q8_0.gguf_file"}
    })
    assert files[0].endswith("Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf")
    assert files[1].endswith("Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf")
    assert files[-1].endswith("Qwen4-35B-A3B-engram-Q8_0.gguf_file")
    assert len(files) == 3


def test_model_files_single_file():
    assert model_sync.model_files("store://llm-models/x.gguf") == [
        "store://llm-models/x.gguf"]

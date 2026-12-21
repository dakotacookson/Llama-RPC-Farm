"""Model card metadata is read from ModelInfo.card_data (a ModelCardData, not a dict)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from huggingface_hub.hf_api import ModelInfo  # noqa: E402

import hf_downloader  # noqa: E402


def test_card_data_is_read_for_license_and_base_model():
    info = ModelInfo(id="owner/model", card_data={"base_model": "owner/base", "license": "apache-2.0"}, tags=[])
    assert hf_downloader._card_dict(info) == {"base_model": "owner/base", "license": "apache-2.0"}
    assert hf_downloader._license_meta(info) == "apache-2.0"


def test_missing_card_data_is_empty():
    info = ModelInfo(id="owner/model", tags=[])
    assert hf_downloader._card_dict(info) == {}

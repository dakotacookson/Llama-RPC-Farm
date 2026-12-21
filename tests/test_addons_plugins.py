import json

import pytest


def test_plugin_store_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    from farm_addons import plugins_store
    assert plugins_store.list_plugins() == []
    plugins_store.save_plugin("demo", {
        "name": "Demo", "enabled": True, "timeout_ms": 1000,
    }, "module.exports = {};")
    items = plugins_store.list_plugins()
    assert items[0]["id"] == "demo" and items[0]["enabled"]
    assert plugins_store.bundle()[0]["code"].startswith("module.exports")
    assert plugins_store.delete_plugin("demo")
    assert plugins_store.list_plugins() == []


def test_shared_commands_store(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    from farm_addons import commands_store
    saved = commands_store.save_commands([
        {"name": "review", "template": "Review $ARGUMENTS"},
        {"name": "", "template": "ignored"},
    ])
    assert len(saved) == 1 and saved[0]["name"] == "review"
    assert commands_store.list_commands()[0]["template"] == "Review $ARGUMENTS"


def test_assistant_uses_shared_commands(monkeypatch):
    from routes import assistant
    monkeypatch.setattr(assistant.commands_store, "list_commands",
                        lambda: [{"name": "global", "template": "Do $ARGUMENTS"}])
    cmds = assistant._commands("o", "")
    assert any(c["name"] == "global" for c in cmds)


def test_plugin_zip_install(monkeypatch, tmp_path):
    import io
    import json
    import zipfile
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    from farm_addons import plugins_store
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("demo/plugin.json", json.dumps({"id": "demo", "name": "Demo"}))
        zf.writestr("demo/index.js", "module.exports = {};")
    out = plugins_store.install_zip(buf.getvalue())
    assert out["id"] == "demo"
    assert plugins_store.bundle()[0]["id"] == "demo"


def test_opencode_package_zip_install(monkeypatch, tmp_path):
    import io
    import json
    import zipfile
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    from farm_addons import plugins_store
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("pkg/package.json", json.dumps({
            "name": "opencode-demo", "main": "dist/index.js",
            "keywords": ["opencode-plugin"],
        }))
        zf.writestr("pkg/dist/index.js", "module.exports = { setup() {} };")
    out = plugins_store.install_zip(buf.getvalue())
    assert out["id"] == "opencode-demo"
    m = plugins_store.list_plugins(include_code=True)[0]
    assert m["code"].startswith("module.exports")
    assert m["format"] == "opencode"


def test_plugin_install_path_and_bundle_files(monkeypatch, tmp_path):
    import json
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path / "cfg"))
    from farm_addons import plugins_store
    src = tmp_path / "pkg"
    src.mkdir()
    (src / "plugin.json").write_text(json.dumps({"id": "pathplug", "name": "Path", "format": "opencode"}))
    (src / "index.js").write_text("module.exports = { setup() {} };")
    # local installs only read from the allowed roots (home, data, stores)
    with pytest.raises(ValueError):
        plugins_store.install_path(str(src))
    monkeypatch.setattr(plugins_store, "local_import_roots", lambda: [str(tmp_path)])
    out = plugins_store.install_path(str(src))
    assert out["id"] == "pathplug"
    bundled = plugins_store.bundle()[0]
    assert any(f["path"] == "index.js" for f in bundled.get("files", []))

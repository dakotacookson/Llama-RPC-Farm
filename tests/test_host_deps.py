"""Host dependency registry: OS/distro-aware detection + install recipes."""
import pytest

import host_deps

# Captured before the autouse fixture stubs `_linux_family`, so the distro
# parser test can exercise the real implementation.
_REAL_LINUX_FAMILY = host_deps._linux_family


@pytest.fixture(autouse=True)
def _no_real_probe(monkeypatch):
    # Never touch the real host: every dep is "present and ready" by default.
    monkeypatch.setattr(
        host_deps, "_detect",
        lambda dep_id: {"present": True, "ready": True,
                        "path": f"/usr/bin/{dep_id}", "version": "test"})
    monkeypatch.setattr(host_deps, "host_os", lambda: "linux")
    monkeypatch.setattr(host_deps, "_linux_family", lambda: "debian")
    monkeypatch.setattr(host_deps, "resolve_arch", lambda: "amd64")


def test_registry_ids_and_order():
    ids = host_deps.dependency_ids()
    assert ids[0] == "python"
    for needed in ("docker", "node", "uv", "pipx", "git"):
        assert needed in ids


def test_status_shape_and_satisfied():
    st = host_deps.status()
    assert st["platform"] == "linux"
    assert st["distro"] == "debian"
    assert st["arch"] == "amd64"
    assert st["missing"] == []
    assert st["satisfied"] is True
    dep = {d["id"]: d for d in st["deps"]}["docker"]
    assert dep["required_by"]
    assert dep["installable"] is True


def test_status_reports_missing_when_not_ready(monkeypatch):
    def fake(dep_id):
        ready = dep_id != "docker"
        return {"present": True, "ready": ready, "path": "/x", "version": "1"}
    monkeypatch.setattr(host_deps, "_detect", fake)
    st = host_deps.status()
    assert "docker" in st["missing"]
    assert st["satisfied"] is False
    docker = {d["id"]: d for d in st["deps"]}["docker"]
    assert docker["satisfied"] is False
    assert "not usable" in docker["reason"]


def test_install_command_is_os_and_family_aware(monkeypatch):
    monkeypatch.setattr(host_deps, "host_os", lambda: "linux")
    monkeypatch.setattr(host_deps, "_linux_family", lambda: "debian")
    assert "apt-get" in host_deps.install_command("docker")

    monkeypatch.setattr(host_deps, "_linux_family", lambda: "fedora")
    assert "dnf" in host_deps.install_command("docker")

    monkeypatch.setattr(host_deps, "_linux_family", lambda: "arch")
    assert "pacman" in host_deps.install_command("docker")

    monkeypatch.setattr(host_deps, "host_os", lambda: "macos")
    assert "brew" in host_deps.install_command("docker")

    monkeypatch.setattr(host_deps, "host_os", lambda: "windows")
    assert "winget" in host_deps.install_command("docker")


def test_docker_has_no_installer_for_unknown_linux_family(monkeypatch):
    monkeypatch.setattr(host_deps, "_linux_family", lambda: "plan9")
    # Falls back to the generic linux note rather than guessing a package mgr.
    assert host_deps.install_command("docker") == host_deps._REGISTRY[
        "docker"]["install"]["linux"]


def test_python_is_not_auto_installable():
    assert host_deps.install_command("python") is None
    dep = host_deps.dep_status("python")
    assert dep["installable"] is False


def test_run_install_dry_run_streams_without_executing(monkeypatch):
    events = list(host_deps.run_install("docker", dry_run=True))
    assert events[0]["event"] == "log"
    assert any(e.get("event") == "done" for e in events)
    done = events[-1]
    assert done["event"] == "done"
    assert done["dry_run"] is True
    # dry-run must not claim success just because the dep is already present
    assert done["ok"] is False


def test_run_install_unknown_raises():
    with pytest.raises(KeyError):
        list(host_deps.run_install("nope"))


def test_docker_available_uses_detect(monkeypatch):
    monkeypatch.setattr(host_deps, "_detect",
                        lambda dep_id: {"present": True, "ready": True})
    assert host_deps.docker_available() is True
    monkeypatch.setattr(host_deps, "_detect",
                        lambda dep_id: {"present": True, "ready": False})
    assert host_deps.docker_available() is False


@pytest.mark.parametrize("os_name", ["linux", "macos", "windows"])
@pytest.mark.parametrize("dep_id", ["docker", "node", "uv", "pipx", "git"])
def test_every_installable_dep_has_a_command_per_os(monkeypatch, dep_id, os_name):
    monkeypatch.setattr(host_deps, "host_os", lambda: os_name)
    monkeypatch.setattr(host_deps, "_linux_family", lambda: "debian")
    cmd = host_deps.install_command(dep_id)
    assert isinstance(cmd, str) and cmd.strip(), f"{dep_id} on {os_name}"


@pytest.mark.parametrize("release,expected", [
    ({"ID": "ubuntu"}, "debian"),
    ({"ID": "debian"}, "debian"),
    ({"ID": "linuxmint", "ID_LIKE": "ubuntu debian"}, "debian"),
    ({"ID": "fedora"}, "fedora"),
    ({"ID": "rhel"}, "rhel"),
    ({"ID": "centos"}, "rhel"),
    ({"ID": "arch"}, "arch"),
    ({"ID": "opensuse-leap", "ID_LIKE": "suse"}, "suse"),
    ({"ID": "alpine"}, "linux"),
    ({}, "linux"),
])
def test_linux_family_from_os_release(monkeypatch, release, expected):
    monkeypatch.setattr(host_deps, "_linux_family", _REAL_LINUX_FAMILY)
    monkeypatch.setattr(host_deps, "_os_release", lambda: release)
    assert host_deps._linux_family() == expected


def test_registry_entries_are_complete():
    for dep_id in host_deps.dependency_ids():
        dep = host_deps._REGISTRY[dep_id]
        assert dep.get("name")
        assert isinstance(dep.get("required_by"), list)
        assert isinstance(dep.get("install"), dict)
        for os_name in ("windows", "macos"):
            if dep_id == "python":
                assert not dep["install"].get(os_name)
            else:
                assert dep["install"].get(os_name)

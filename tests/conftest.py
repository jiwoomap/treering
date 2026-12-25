import pytest


@pytest.fixture(autouse=True)
def _no_real_agent_data(monkeypatch, tmp_path_factory):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path_factory.mktemp("xdg-data")))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path_factory.mktemp("xdg-cache")))
    monkeypatch.delenv("TREERING_GROK_BUILD_DB", raising=False)
    monkeypatch.setenv("TREERING_CURSOR_DB", str(tmp_path_factory.mktemp("state") / "none.vscdb"))
    monkeypatch.setenv("TREERING_CLAUDE_DIR", str(tmp_path_factory.mktemp("claude")))
    monkeypatch.setenv("TREERING_CODEX_DIR", str(tmp_path_factory.mktemp("codex")))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("TREERING_CODEX_BIN", "no-codex-in-tests")
    monkeypatch.setenv("TREERING_CURSOR_PROJECTS", str(tmp_path_factory.mktemp("cursor-projects")))

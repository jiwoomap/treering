import pytest


@pytest.fixture(autouse=True)
def _no_real_agent_data(monkeypatch, tmp_path_factory):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path_factory.mktemp("xdg-data")))

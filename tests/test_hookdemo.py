import pytest

from treering.cli import main


def test_hook_demo_shows_decisions_and_catches_the_edit(capsys):
    assert main(["demo", "--hook"]) == 0
    out = capsys.readouterr().out
    assert "\033[" not in out
    lines = [line.split() for line in out.splitlines()]
    assert ["allow", "Bash", "pytest", "-q"] in lines
    assert ["deny", "Read", "~/.ssh/id_rsa"] in lines
    assert ["ask", "Bash", "git", "push", "-f", "origin", "main"] in lines
    assert "ssh-key: reads or writes an SSH private key" in out
    assert out.index("chain    intact (4 rings)") < out.index("chain    TAMPERED at ring 1")


def test_hook_demo_refuses_a_persistent_log(tmp_path):
    with pytest.raises(SystemExit):
        main(["demo", "--hook", "--log", str(tmp_path / "rings.jsonl")])
    assert not (tmp_path / "rings.jsonl").exists()

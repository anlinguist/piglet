from __future__ import annotations

from piglet.devenv import load_env_file


def test_load_env_file(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("# comment\nA=plain\nB=val   # trailing comment\nC='has # hash'\nD=\nE=already\nF=a#b\n")
    for k in "ABCDF":
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("E", "env-wins")
    load_env_file(f)
    import os
    assert [os.environ[k] for k in "ABCDEF"] == ["plain", "val", "has # hash", "", "env-wins", "a#b"]

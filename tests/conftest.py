import pytest


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for name in ("LANGFUSE_BASE_URL", "OLLAMA_MODEL", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "runs.sqlite3"))

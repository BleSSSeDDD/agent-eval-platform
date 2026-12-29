import pytest


@pytest.fixture(autouse=True)
def isolate_server_settings(monkeypatch):
    for key in (
        "EVAL_USERS_FILE",
        "EVAL_RUNNERS_FILE",
        "DATABASE_URL",
        "OLLAMA_MODEL",
        "LANGFUSE_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)

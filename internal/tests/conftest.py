import pytest

from factgate_internal.config import Settings
from factgate_internal.users import add_user
from factgate_internal.workflow import FactGate


@pytest.fixture
def settings(tmp_path):
    s = Settings()
    s.home = tmp_path / "home"
    return s


@pytest.fixture
def fg(settings):
    return FactGate(settings, llm=None)


@pytest.fixture
def users(settings):
    settings.ensure_dirs()
    return (add_user(settings.users_path, "author1", "author", "password-1"),
            add_user(settings.users_path, "sec1", "security", "password-2"))


class FakeLLM:
    """테스트용 로컬 LLM. handlers: 시스템 프롬프트에 든 키워드 → 응답(dict) 또는 예외."""
    model = "fake"
    embed_model = None

    def __init__(self, handlers=None, embeddings=None):
        self.handlers = handlers or {}
        self.embeddings = embeddings
        if embeddings is not None:
            self.embed_model = "fake-embed"
        self.calls = []

    def chat_json(self, system, user):
        self.calls.append((system[:20], user))
        for key, resp in self.handlers.items():
            if key in system:
                if isinstance(resp, Exception):
                    raise resp
                return resp(user) if callable(resp) else resp
        return {}

    def embed(self, texts):
        return self.embeddings(texts)

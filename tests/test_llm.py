"""Tests de llm.py avec un fournisseur factice (plan, section 13).

Aucun appel réseau : le client Gemini est remplacé par un double.
"""

from __future__ import annotations

import dataclasses
import json

import pytest
from google.genai.errors import ServerError

from app.llm import (
    MAX_ATTEMPTS,
    RETRY_DELAYS_SECONDS,
    ExtractError,
    ModelUnavailableError,
    RateLimitError,
    extract,
    health_check,
)
from app.settings import settings


class _FakeResponse:
    def __init__(self, text: str):
        self.text = text


class _FakeModels:
    def __init__(self, text: str):
        self._text = text

    def generate_content(self, **kwargs):
        return _FakeResponse(self._text)


class _FakeClient:
    def __init__(self, text: str):
        self.models = _FakeModels(text)


def test_extract_returns_parsed_json():
    payload = {
        "periode": {"debut": "2026-09-14", "fin": "2026-09-20"},
        "creneaux": [{"date": "2026-09-15", "debut": "09:00", "fin": "17:30", "lieu": "Site B"}],
    }
    client = _FakeClient(json.dumps(payload))

    result = extract(b"fake-png-bytes", client=client)

    assert result == payload


def test_extract_malformed_json_raises_clean_error():
    client = _FakeClient("ceci n'est pas du json")

    with pytest.raises(ExtractError):
        extract(b"fake-png-bytes", client=client)


def test_extract_missing_keys_raises_clean_error():
    client = _FakeClient(json.dumps({"autre_chose": True}))

    with pytest.raises(ExtractError):
        extract(b"fake-png-bytes", client=client)


def test_extract_provider_exception_raises_clean_error():
    class _BrokenModels:
        def generate_content(self, **kwargs):
            raise RuntimeError("panne réseau simulée")

    class _BrokenClient:
        models = _BrokenModels()

    with pytest.raises(ExtractError):
        extract(b"fake-png-bytes", client=_BrokenClient())


def test_extract_redacts_api_key_from_error_message():
    """Jamais de secret dans les logs (CLAUDE.md) : le message d'erreur peut
    finir journalisé, la clé API ne doit jamais y apparaître en clair."""

    class _BrokenModels:
        def generate_content(self, **kwargs):
            raise RuntimeError(f"401 unauthorized, key={settings.llm_api_key}")

    class _BrokenClient:
        models = _BrokenModels()

    with pytest.raises(ExtractError) as exc_info:
        extract(b"fake-png-bytes", client=_BrokenClient())

    assert settings.llm_api_key not in str(exc_info.value)
    assert "***" in str(exc_info.value)


def _server_error() -> ServerError:
    return ServerError(503, {"error": {"code": 503, "message": "experiencing high demand"}}, None)


def test_extract_retries_on_server_error_then_succeeds(monkeypatch):
    monkeypatch.setattr("app.llm.time.sleep", lambda seconds: None)
    payload = {"periode": {"debut": "2026-09-14", "fin": "2026-09-20"}, "creneaux": []}
    calls = []

    class _FlakyModels:
        def generate_content(self, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise _server_error()
            return _FakeResponse(json.dumps(payload))

    class _FlakyClient:
        models = _FlakyModels()

    result = extract(b"fake-png-bytes", client=_FlakyClient())

    assert result == payload
    assert len(calls) == 2


def test_extract_gives_up_after_max_attempts_on_persistent_server_error(monkeypatch):
    monkeypatch.setattr("app.llm.time.sleep", lambda seconds: None)
    calls = []

    class _AlwaysDownModels:
        def generate_content(self, **kwargs):
            calls.append(1)
            raise _server_error()

    class _AlwaysDownClient:
        models = _AlwaysDownModels()

    with pytest.raises(ExtractError):
        extract(b"fake-png-bytes", client=_AlwaysDownClient())

    assert len(calls) == MAX_ATTEMPTS


def test_extract_does_not_retry_non_server_errors():
    calls = []

    class _BrokenModels:
        def generate_content(self, **kwargs):
            calls.append(1)
            raise RuntimeError("panne non reessayable")

    class _BrokenClient:
        models = _BrokenModels()

    with pytest.raises(ExtractError):
        extract(b"fake-png-bytes", client=_BrokenClient())

    assert len(calls) == 1


def test_extract_raises_rate_limit_error_on_quota_exhausted():
    calls = []

    class _QuotaExhaustedModels:
        def generate_content(self, **kwargs):
            calls.append(1)
            raise RuntimeError(
                "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, "
                "'message': 'quota exceeded', 'status': 'RESOURCE_EXHAUSTED'}}"
            )

    class _QuotaExhaustedClient:
        models = _QuotaExhaustedModels()

    with pytest.raises(RateLimitError):
        extract(b"fake-png-bytes", client=_QuotaExhaustedClient())

    # Reessayer tout de suite n'aiderait pas contre un quota depasse.
    assert len(calls) == 1


def test_health_check_succeeds_on_trivial_json_without_periode_creneaux():
    """Le test de sante ne doit pas dependre du schema periode/creneaux
    reel : un JSON trivial suffit, contrairement a extract()."""
    client = _FakeClient(json.dumps({"ok": True}))

    results = health_check(client=client)

    assert [(r.model, r.ok) for r in results] == [(settings.llm_models[0], True)]


def test_health_check_reports_provider_exception_as_failed_model():
    class _BrokenModels:
        def generate_content(self, **kwargs):
            raise RuntimeError("panne modele simulee")

    class _BrokenClient:
        models = _BrokenModels()

    [result] = health_check(client=_BrokenClient())

    assert not result.ok
    assert "panne modele simulee" in result.detail


PAYLOAD = {"periode": {"debut": "2026-09-14", "fin": "2026-09-20"}, "creneaux": []}


def _with_models(monkeypatch, *models: str) -> None:
    """Chaîne de modèles pour un test : `settings` est figé, on injecte une
    copie modifiée dans le module llm."""
    monkeypatch.setattr("app.llm.settings", dataclasses.replace(settings, llm_models=models))


def _quota_error() -> RuntimeError:
    return RuntimeError(
        "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, "
        "'message': 'quota exceeded', 'status': 'RESOURCE_EXHAUSTED'}}"
    )


class _ChainClient:
    """Faux client qui répond selon le modèle demandé : une exception à lever
    ou un texte à renvoyer. Garde la trace des modèles appelés, dans l'ordre."""

    def __init__(self, behaviours: dict[str, Exception | str]):
        self.calls: list[str] = []
        self._behaviours = behaviours
        self.models = self

    def generate_content(self, **kwargs):
        model = kwargs["model"]
        self.calls.append(model)
        behaviour = self._behaviours[model]
        if isinstance(behaviour, Exception):
            raise behaviour
        return _FakeResponse(behaviour)


def test_extract_falls_back_to_next_model_on_quota_exhausted(monkeypatch):
    """Retour utilisateur : « le modèle plante car trop de demandes ». Les
    quotas du tier gratuit sont comptés par modèle : le suivant répond."""
    _with_models(monkeypatch, "premier", "second")
    client = _ChainClient({"premier": _quota_error(), "second": json.dumps(PAYLOAD)})

    result = extract(b"fake-png-bytes", client=client)

    assert result == PAYLOAD
    assert client.calls == ["premier", "second"]


def test_extract_falls_back_at_once_when_a_model_is_saturated(monkeypatch):
    """Demande utilisateur : « rendre l'appli beaucoup plus rapide ». Un
    modèle saturé (5xx) ne fait plus attendre 20 s avant d'essayer le
    suivant : le suivant est appelé tout de suite, sans aucune pause."""
    waits: list[float] = []
    monkeypatch.setattr("app.llm.time.sleep", waits.append)
    _with_models(monkeypatch, "premier", "second")
    client = _ChainClient({"premier": _server_error(), "second": json.dumps(PAYLOAD)})

    result = extract(b"fake-png-bytes", client=client)

    assert result == PAYLOAD
    assert client.calls == ["premier", "second"]
    assert waits == []


def test_extract_raises_rate_limit_error_when_every_model_is_exhausted(monkeypatch):
    _with_models(monkeypatch, "premier", "second")
    client = _ChainClient({"premier": _quota_error(), "second": _quota_error()})

    with pytest.raises(RateLimitError) as exc_info:
        extract(b"fake-png-bytes", client=client)

    assert client.calls == ["premier", "second"]
    assert "premier" in str(exc_info.value)
    assert "second" in str(exc_info.value)


def test_extract_mixed_failures_raise_model_unavailable_error(monkeypatch):
    """Quota sur l'un, panne sur l'autre : ce n'est plus un simple « quota
    atteint », mais c'est toujours la chaîne de modèles qui est saturée, pas
    l'image qui est illisible."""
    monkeypatch.setattr("app.llm.time.sleep", lambda seconds: None)
    _with_models(monkeypatch, "premier", "second")
    client = _ChainClient({"premier": _quota_error(), "second": _server_error()})

    with pytest.raises(ModelUnavailableError) as exc_info:
        extract(b"fake-png-bytes", client=client)

    assert not isinstance(exc_info.value, RateLimitError)


def test_extract_does_not_fall_back_on_non_capacity_errors(monkeypatch):
    """Clé invalide, requête refusée... : ça se reproduirait à l'identique sur
    le modèle suivant, autant échouer tout de suite et clairement."""
    _with_models(monkeypatch, "premier", "second")
    client = _ChainClient({"premier": RuntimeError("400 INVALID_ARGUMENT"), "second": "{}"})

    with pytest.raises(ExtractError):
        extract(b"fake-png-bytes", client=client)

    assert client.calls == ["premier"]


def _not_found_error() -> RuntimeError:
    return RuntimeError(
        "404 NOT_FOUND. {'error': {'code': 404, 'message': 'models/gemini-faux is not "
        "found for API version v1beta', 'status': 'NOT_FOUND'}}"
    )


def test_extract_skips_a_model_that_does_not_exist(monkeypatch):
    """Nom faux ou modèle retiré par Google dans LLM_MODELS : ça ne concerne
    que ce modèle, le suivant peut répondre (contrairement à une clé invalide)."""
    _with_models(monkeypatch, "gemini-faux", "second")
    client = _ChainClient({"gemini-faux": _not_found_error(), "second": json.dumps(PAYLOAD)})

    result = extract(b"fake-png-bytes", client=client)

    assert result == PAYLOAD
    assert client.calls == ["gemini-faux", "second"]


def test_extract_saturated_and_retired_models_raise_model_unavailable_error(monkeypatch):
    """Cas vu en production : les deux premiers modèles saturés (503), les
    deux suivants retirés par Google (404). Rien à voir avec l'image : c'est
    `ModelUnavailableError`, pas une erreur de lecture."""
    monkeypatch.setattr("app.llm.time.sleep", lambda seconds: None)
    _with_models(monkeypatch, "sature", "retire")
    client = _ChainClient({"sature": _server_error(), "retire": _not_found_error()})

    with pytest.raises(ModelUnavailableError) as exc_info:
        extract(b"fake-png-bytes", client=client)

    assert not isinstance(exc_info.value, RateLimitError)
    assert "sature" in str(exc_info.value)
    assert "retire" in str(exc_info.value)
    # Le modèle retiré n'est essayé qu'une fois ; le saturé, à chaque tour.
    assert client.calls == ["sature", "retire"] + ["sature"] * (MAX_ATTEMPTS - 1)


def test_extract_waits_longer_before_the_last_retry(monkeypatch):
    """Un pic de demande dure souvent plus de quelques secondes : la dernière
    tentative sur un modèle saturé attend plus longtemps que la première."""
    waits: list[float] = []
    monkeypatch.setattr("app.llm.time.sleep", waits.append)
    _with_models(monkeypatch, "seul")
    client = _ChainClient({"seul": _server_error()})

    with pytest.raises(ModelUnavailableError):
        extract(b"fake-png-bytes", client=client)

    assert waits == list(RETRY_DELAYS_SECONDS)
    assert waits == sorted(waits)
    assert len(client.calls) == MAX_ATTEMPTS


def test_extract_unreadable_answer_is_not_a_model_unavailability():
    """Une réponse illisible n'est pas une saturation : le message « le modèle
    n'a pas réussi à lire l'image » reste le bon."""
    with pytest.raises(ExtractError) as exc_info:
        extract(b"fake-png-bytes", client=_FakeClient("pas du json"))

    assert not isinstance(exc_info.value, ModelUnavailableError)


def test_health_check_tests_every_model_without_fallback(monkeypatch):
    """Avec le repli, un nom faux en deuxième position passerait inaperçu tant
    que le premier répond : le test de santé essaie chaque modèle séparément."""
    _with_models(monkeypatch, "premier", "gemini-faux", "troisieme")
    client = _ChainClient(
        {
            "premier": json.dumps({"ok": True}),
            "gemini-faux": _not_found_error(),
            "troisieme": _quota_error(),
        }
    )

    results = health_check(client=client)

    assert [(r.model, r.ok) for r in results] == [
        ("premier", True),
        ("gemini-faux", False),
        ("troisieme", False),
    ]
    assert "NOT_FOUND" in results[1].detail
    assert "RESOURCE_EXHAUSTED" in results[2].detail
    assert client.calls == ["premier", "gemini-faux", "troisieme"]


def test_extract_retries_every_saturated_model_after_each_pause(monkeypatch):
    """Tous saturés : un tour complet des modèles, une pause, un autre tour…
    Un quota (429) n'est jamais réessayé dans le même dépôt."""
    waits: list[float] = []
    monkeypatch.setattr("app.llm.time.sleep", waits.append)
    _with_models(monkeypatch, "premier", "quota", "second")
    client = _ChainClient(
        {"premier": _server_error(), "quota": _quota_error(), "second": _server_error()}
    )

    with pytest.raises(ModelUnavailableError):
        extract(b"fake-png-bytes", client=client)

    assert client.calls == ["premier", "quota", "second"] + ["premier", "second"] * (
        MAX_ATTEMPTS - 1
    )
    assert waits == list(RETRY_DELAYS_SECONDS)


class _RecordingClient(_ChainClient):
    def __init__(self, behaviours):
        super().__init__(behaviours)
        self.configs: list = []

    def generate_content(self, **kwargs):
        self.configs.append(kwargs["config"])
        return super().generate_content(**kwargs)


def test_extract_asks_for_a_low_thinking_level(monkeypatch):
    """La réflexion « medium » par défaut des modèles Flash est ce qui coûte
    le plus de temps de réponse : « low » suffit pour lire un tableau."""
    _with_models(monkeypatch, "seul")
    client = _RecordingClient({"seul": json.dumps(PAYLOAD)})

    extract(b"fake-png-bytes", client=client)

    assert client.configs[0].thinking_config.thinking_level.value == "LOW"


def test_extract_retries_without_thinking_when_a_model_rejects_it(monkeypatch):
    _with_models(monkeypatch, "ancien-modele")
    monkeypatch.setattr("app.llm._NO_THINKING", set())
    answers = iter(
        [
            RuntimeError("400 INVALID_ARGUMENT. Thinking level is not supported for this model."),
            json.dumps(PAYLOAD),
        ]
    )

    class _Client(_RecordingClient):
        def generate_content(self, **kwargs):
            self.configs.append(kwargs["config"])
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return _FakeResponse(answer)

    client = _Client({})

    assert extract(b"fake-png-bytes", client=client) == PAYLOAD
    assert client.configs[0].thinking_config is not None
    assert client.configs[1].thinking_config is None


def test_extract_without_thinking_setting_leaves_google_default(monkeypatch):
    monkeypatch.setattr(
        "app.llm.settings",
        dataclasses.replace(settings, llm_models=("seul",), llm_thinking_level=None),
    )
    client = _RecordingClient({"seul": json.dumps(PAYLOAD)})

    extract(b"fake-png-bytes", client=client)

    assert client.configs[0].thinking_config is None


def test_extract_timeout_moves_on_to_the_next_model(monkeypatch):
    """Requête bloquée chez Google : le délai maximal (LLM_TIMEOUT_SECONDS)
    la coupe, et elle compte comme une saturation, pas une image illisible."""
    import httpx

    monkeypatch.setattr("app.llm.time.sleep", lambda seconds: None)
    _with_models(monkeypatch, "lent", "second")
    client = _ChainClient({"lent": httpx.ReadTimeout("timed out"), "second": json.dumps(PAYLOAD)})

    assert extract(b"fake-png-bytes", client=client) == PAYLOAD
    assert client.calls == ["lent", "second"]

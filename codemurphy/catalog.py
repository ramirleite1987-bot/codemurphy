"""Live model lists for the panel: which models a provider offers right now.

Only providers with a list the panel can read are here. The list is read on the server (the page may only talk to the
panel) and reduced to the fields the page shows. A key is optional: with it, OpenCode lists only what that key can use.
"""
from http import HTTPStatus

from .http import RequestError, json_request
from .installer import MODEL_NAME
from .panel_api import PanelError
from .providers import USER_AGENT

URLS = {"opencode-go": "https://opencode.ai/inference/go/v1/models"}
MAX_MODELS = 500


def _dict(value):
    return value if isinstance(value, dict) else {}


def _count(value):
    return value if type(value) is int and value > 0 else None


def _free(cost):
    text = _dict(_dict(cost).get("text"))
    prices = [_dict(text.get(side)).get("price") for side in ("input", "output")]
    return all(type(p) in (int, float) and p == 0 for p in prices)


def list_models(provider, key=None, request=None):
    """Chat models of the provider, by name. Raises PanelError; the status tells a refused key (401, 403) apart."""
    if provider not in URLS:
        raise PanelError("Este provedor não tem lista de modelos no painel")
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if key:
        headers["Authorization"] = "Bearer " + key
    try:
        reply = (request or json_request)(URLS[provider], headers=headers, timeout=15, limit=8_000_000)
    except RequestError as exc:
        if exc.status == 401:
            raise PanelError("O provedor recusou a chave (HTTP 401)", HTTPStatus.UNAUTHORIZED) from None
        if exc.status == 403:
            raise PanelError("A chave não pode ler a lista de modelos (HTTP 403)", HTTPStatus.FORBIDDEN) from None
        raise PanelError(f"Não consegui ler a lista de modelos: {exc}", HTTPStatus.BAD_GATEWAY) from None
    entries = reply.get("data") if isinstance(reply, dict) else None
    if not isinstance(entries, list):
        raise PanelError("A lista de modelos veio em um formato inesperado", HTTPStatus.BAD_GATEWAY)
    models = {}
    for entry in entries[:MAX_MODELS]:
        entry = _dict(entry)
        name = entry.get("id")
        # Without its metadata source the API sends only id/object/created, so a missing type is kept.
        if not isinstance(name, str) or not MODEL_NAME.fullmatch(name) or entry.get("type", "chat") != "chat":
            continue
        go, limit = _dict(entry.get("go")), _dict(entry.get("limit"))
        label = entry.get("name")
        models[name] = {
            "id": name, "name": " ".join(label.split())[:120] if isinstance(label, str) and label.strip() else name,
            "context": _count(limit.get("context")), "output": _count(limit.get("output")),
            "zdr": go.get("zdr") if type(go.get("zdr")) is bool else None,
            "training": go.get("training") is True, "free": _free(entry.get("cost"))}
    return sorted(models.values(), key=lambda m: (m["name"].casefold(), m["id"]))

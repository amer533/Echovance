"""Extraction-configuration identity (see models.ExtractionConfig).

`definition(provider, model, request=None)` is built only from canonical, non-secret configuration data; its SHA-256
over the canonical JSON (sorted keys, compact separators, UTF-8) is the identity. API keys, base URLs, credentials and
timestamps are deliberately excluded. Grouping policy/revisions and trend rules/cohorts are NOT part of it: they are
recorded separately on the derived snapshots, so regrouping never forces another provider request.

Format history (stored definitions are never rewritten; a new format simply yields new identities):
  extraction-identity-v1  prompt, schema, taxonomy, validator, acceptance policy, guide, preprocessing.
  extraction-identity-v2  + the provider REQUEST parameters that affect generation (sampling temperature, with an
                          omitted parameter distinct from an explicit value, and the output-token limit). They are
                          taken from the client that actually sends the request (`for_client`), so a custom client
                          cannot run different parameters under a settings-derived identity; a provider that does
                          not report its parameters gets an explicit "unreported" marker, never the settings values.
"""
from __future__ import annotations

import hashlib
import json

from django.conf import settings

from feedback import decision_guide, taxonomy

from . import extraction

IDENTITY_FORMAT = "extraction-identity-v2"
OMITTED = "omitted"  # a parameter the request does not send (e.g. temperature for reasoning models)
UNREPORTED = "unreported-by-provider"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_json(data) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def settings_request(provider: str) -> dict:
    """Request parameters the settings would give a client of this provider (get_llm_client builds it from them)."""
    if provider == "mock":
        return {"kind": "local deterministic test double (no sampling)"}
    cfg = settings.LLM
    temperature = cfg["TEMPERATURE"]
    return {"temperature": OMITTED if temperature is None else float(temperature),
            "max_output_tokens": int(cfg["MAX_OUTPUT_TOKENS"]), "response_format": "json_schema strict"}


def client_request(client) -> dict:
    """Request parameters reported by the provider object that will actually send the request."""
    provider = getattr(client, "provider", client)
    report = getattr(provider, "request_parameters", None)
    return report() if callable(report) else {"parameters": UNREPORTED}


def definition(provider: str, model: str, request: dict | None = None) -> dict:
    return {
        "format": IDENTITY_FORMAT,
        "provider": provider,
        "configured_model": model,  # the alias as configured; the provider's returned id is stored per analysis
        "request": request if request is not None else settings_request(provider),
        "prompt_version": extraction.PROMPT_VERSION,
        "prompt_sha256": _sha(extraction.SYSTEM_PROMPT),
        "schema_sha256": _sha(canonical_json(extraction.OUTPUT_SCHEMA)),
        "taxonomy_version": taxonomy.TAXONOMY_VERSION,
        "taxonomy_sha256": _sha(taxonomy.describe_for_prompt()),
        "validator_version": extraction.VALIDATOR_VERSION,
        "acceptance_policy": extraction.ACCEPTANCE_POLICY,
        "decision_guide_version": decision_guide.GUIDE_VERSION,
        "preprocessing": {"context_policy": extraction.CONTEXT_POLICY,
                          "max_input_chars": settings.LLM["MAX_INPUT_CHARS"],
                          "redaction": "feedback.ai.privacy outbound redaction + import-time redaction"},
    }


def config_hash(defn: dict) -> str:
    return _sha(canonical_json(defn))


def definition_for_client(client) -> dict:
    return definition(client.provider_name, client.model, client_request(client))


def _get_or_create(defn: dict):
    from feedback.models import ExtractionConfig
    obj, _ = ExtractionConfig.objects.get_or_create(
        config_hash=config_hash(defn),
        defaults={"definition": defn, "provider": defn["provider"], "model_name": defn["configured_model"],
                  "prompt_version": defn["prompt_version"], "validator_version": defn["validator_version"],
                  "acceptance_policy": defn["acceptance_policy"]})
    return obj


def current_config(provider: str, model: str):
    """ExtractionConfig for the running code and the SETTINGS-derived request parameters (no client at hand)."""
    return _get_or_create(definition(provider, model))


def config_for_client(client):
    """ExtractionConfig for the running code and the parameters of the client that will send the requests."""
    return _get_or_create(definition_for_client(client))

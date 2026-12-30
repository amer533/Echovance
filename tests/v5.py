"""Builders for INVENTED extract-v5 model outputs (observations with mapping and issue_key) used by several tests.

Simulated outputs only: they exercise the application's validation, acceptance, persistence and counting. They say
nothing about how a real model classifies messages.
"""
from __future__ import annotations

import json

import httpx

from feedback.ai.client import LLMClient, MockProvider
from feedback.services import llm_budget
from feedback.services.analysis import AnalysisService
from tests import factories
from tests.fake_openai import chat_completion
from tests.fake_openai import provider as fake_openai_provider


def obs(key, evidence, basis="explicit", mapping="known_mapping", sent="negative",
        desc="The customer reports a problem."):
    return {"description": desc, "evidence": evidence, "basis": basis, "mapping": mapping, "issue_key": key,
            "sentiment": sent}


def out(observations, mtype="complaint", concern="", sentiment=None):
    return {"message_type": mtype, "overall_sentiment": sentiment or ("negative" if mtype == "complaint" else "neutral"),
            "observations": list(observations), "concern": concern}


def mock_service(payload, model="mock-keyword-v2"):
    reply = payload if isinstance(payload, str) or callable(payload) else json.dumps(payload)
    responder = reply if callable(reply) else (lambda s, u: reply)
    return AnalysisService(LLMClient(MockProvider(model=model, responder=responder), sleep=lambda s: None))


def run_with(payload, text, created=None, b=None):
    m = factories.message(b, text=text, created=created)
    mock_service(payload).run(limit=5, message_ids=[m.pk])
    return m, m.analyses.get(is_current=True) if m.analyses.filter(is_current=True).exists() else m.analyses.get()


def real_client_with(settings, reply, authorize=5):
    """The installed openai SDK over a fake HTTP transport (no network), within the real request budget."""
    settings.ECHOVANCE_AI_MODE = "real"
    settings.LLM = {**settings.LLM, "PROVIDER": "openai", "OPENAI_API_KEY": "sk-test", "RATE_LIMIT_RPM": 60000,
                    "MAX_RETRIES": 0}
    llm_budget.authorize(authorize)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        body = reply(len(calls)) if callable(reply) else reply
        return httpx.Response(200, json=chat_completion(json.dumps(body), model="gpt-4o-mini-2024-07-18"))

    client = LLMClient(fake_openai_provider(handler), max_retries=0, guard=llm_budget.RequestBudget(),
                       sleep=lambda s: None)
    return client, calls

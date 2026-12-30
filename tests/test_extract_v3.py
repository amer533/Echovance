"""extract-v3 / validator-2 (offline): valid-pair schema, retained sanitised audit, accepted-vs-rejected separation,
letters-or-digits evidence, and provenance.

extract-v3/v4 are HISTORY now (the runtime is extract-v5). The validator tests below name the legacy prompt version
explicitly and the schema tests use the legacy schema. The same safeguards for the current pipeline (strict schema
through the SDK, no remapping, audit sanitisation, audit never exposed, succeeded-only reuse) are tested with
extract-v5 output in tests/test_extract_v5.py.

Every message and model output here is INVENTED; the provider replies are simulated. These tests show that the
application constrains, validates and records model output as intended. They say nothing about how accurately a
real model classifies messages.
"""
import pytest
from django.urls import reverse

from feedback import taxonomy
from feedback.ai import extraction
from feedback.models import MessageAnalysis
from tests import factories


def validate_extraction(data, text, prompt_version="extract-v3"):
    return extraction.validate_extraction(data, text, prompt_version=prompt_version)


def asp(cat, sub, ev, basis="explicit", sent="negative", symptoms=(), summary="The customer reports a problem."):
    """An extract-v3 aspect: the pair is nested in `classification`."""
    return {"classification": {"category": cat, "subtype": sub}, "sentiment": sent, "summary": summary,
            "evidence": ev, "evidence_basis": basis, "related_symptoms": list(symptoms)}


def out(aspects, mtype="complaint", review=False, reason=""):
    return {"message_type": mtype, "is_complaint": mtype == "complaint", "overall_sentiment": "negative",
            "aspects": aspects, "needs_review": review, "review_reason": reason}


# ------------------------------------------------------------------ schema: only valid pairs can be generated
_ALLOWED_KEYWORDS = {"type", "properties", "required", "additionalProperties", "enum", "items", "anyOf"}


def _walk(schema, depth=1, stats=None):
    """Checks OpenAI strict-mode rules on every subschema and collects size statistics."""
    stats = stats if stats is not None else {"properties": 0, "enum_values": 0, "depth": 0}
    assert set(schema) <= _ALLOWED_KEYWORDS, set(schema) - _ALLOWED_KEYWORDS
    stats["depth"] = max(stats["depth"], depth)
    stats["enum_values"] += len(schema.get("enum", []))
    if "anyOf" in schema:
        for branch in schema["anyOf"]:
            _walk(branch, depth, stats)
    if schema.get("type") == "object":
        assert schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"])  # strict: every property required
        stats["properties"] += len(schema["properties"])
        for sub in schema["properties"].values():
            _walk(sub, depth + 1, stats)
    if schema.get("type") == "array":
        _walk(schema["items"], depth + 1, stats)
    return stats


@pytest.mark.parametrize("s", [extraction.LEGACY_OUTPUT_SCHEMA, extraction.OUTPUT_SCHEMA], ids=["v3-v4", "v5"])
def test_schema_follows_strict_structured_output_rules(s):
    assert s["type"] == "object" and "anyOf" not in s  # the root must be an object, not anyOf
    stats = _walk(s)
    # Well inside OpenAI's documented strict-mode limits (even the older, tighter 100 properties / 5 levels).
    assert stats["properties"] <= 100 and stats["depth"] <= 5 and stats["enum_values"] <= 500


def _valid(instance, schema) -> bool:
    """Minimal JSON-Schema check for exactly the keywords this schema uses (no extra dependency)."""
    if "anyOf" in schema:
        return any(_valid(instance, b) for b in schema["anyOf"])
    t = schema.get("type")
    if t == "object":
        return (isinstance(instance, dict) and set(instance) == set(schema["required"])
                and all(_valid(instance[k], schema["properties"][k]) for k in instance))
    if t == "array":
        return isinstance(instance, list) and all(_valid(x, schema["items"]) for x in instance)
    if t == "string":
        return isinstance(instance, str) and ("enum" not in schema or instance in schema["enum"])
    if t == "boolean":
        return isinstance(instance, bool)
    raise AssertionError(f"unexpected schema {schema}")


def test_schema_accepts_every_valid_pair_and_rejects_every_cross_category_pair():
    cls_schema = extraction.LEGACY_OUTPUT_SCHEMA["properties"]["aspects"]["items"]["properties"]["classification"]
    valid = [(c, s) for c, d in taxonomy.CATEGORIES.items() for s in d["subtypes"]]
    for c, s in valid:
        assert _valid({"category": c, "subtype": s}, cls_schema), (c, s)
    invalid = [(c, s) for c in taxonomy.CATEGORIES for s in taxonomy.subtype_codes() if not taxonomy.is_valid(c, s)]
    assert ("application_errors", "service_outage") in invalid and len(invalid) > 200
    for c, s in invalid:
        assert not _valid({"category": c, "subtype": s}, cls_schema), (c, s)
    whole = out([asp("playback_performance", "service_outage", "the app is down")])
    assert _valid(whole, extraction.LEGACY_OUTPUT_SCHEMA)
    flat_v2 = out([{"category": "playback_performance", "subtype": "service_outage", "sentiment": "negative",
                    "summary": "x", "evidence": "x", "evidence_basis": "explicit", "related_symptoms": []}])
    assert not _valid(flat_v2, extraction.LEGACY_OUTPUT_SCHEMA)  # the v2 shape is not what v3 asks for


# ------------------------------------------------------------------ invalid pairs: never remapped, never counted
def test_malformed_classification_is_an_invalid_pair():
    a = asp("playback_performance", "service_outage", "down")
    a["classification"] = "playback_performance.service_outage"
    r = validate_extraction(out([a]), "it is down")
    assert "aspect_0_invalid_category_subtype" in r.review_reasons and not r.aspects
    assert r.audit["model_output"]["aspects"][0]["classification_malformed"] == "str"


# ------------------------------------------------------------------ accepted vs rejected, original indices
def test_flagged_and_dropped_aspects_are_recorded():
    text = "songs stop after a minute and songs stop after a minute"
    payload = out([asp("playback_performance", "other", "songs stop after a minute"),
                   asp("playback_performance", "other", "songs stop after a minute")])
    r = validate_extraction(payload, text)
    assert r.audit["accepted_aspect_indices"] == [0]
    assert r.audit["flagged_aspects"] == [{"index": 0, "reasons": ["uncertain_subtype"]}]
    assert r.audit["rejected_aspects"] == [{"index": 1, "reasons": ["duplicate_issue_key"]}]
    assert r.review_reasons == ["aspect_0_uncertain_subtype"]  # duplicates are not a review reason (unchanged)


# ------------------------------------------------------------------ evidence must contain letters or digits
@pytest.mark.parametrize("evidence", ["😡😡😡", "!!!", "???", "...", "😡 !!", "🔥🔥"])
def test_emoji_or_punctuation_only_evidence_is_rejected_and_retained(evidence):
    text = "the app is down during peak commute time 😡😡😡 !!! ??? ... 😡 !! 🔥🔥"
    r = validate_extraction(out([asp("other_unclear", "other", evidence)]), text)
    assert not r.aspects and "aspect_0_evidence_without_letters_or_digits" in r.review_reasons
    assert r.audit["rejected_aspects"] == [{"index": 0, "reasons": ["evidence_without_letters_or_digits"]}]
    assert r.audit["model_output"]["aspects"][0]["evidence"] == evidence


@pytest.mark.parametrize("text, evidence", [
    ("التطبيق لا يعمل منذ الصباح", "التطبيق لا يعمل"),   # Arabic letters
    ("لا أستطيع تسجيل الدخول 😡", "لا أستطيع تسجيل الدخول 😡"),
    ("I keep getting error 404 on the web player", "404"),  # a bare error code is evidence
    ("رمز الخطأ ٤٠٤ يظهر دائما", "٤٠٤"),                   # Arabic-Indic digits
    ("down again 😡", "down again 😡"),
])
def test_unicode_letters_and_numbers_are_accepted_as_evidence(text, evidence):
    r = validate_extraction(out([asp("application_errors", "error_message", evidence)]), text)
    assert [a.evidence for a in r.aspects] == [evidence]
    assert not any("without_letters" in x for x in r.review_reasons)


def test_has_text_is_unicode_aware():
    assert extraction.has_text("التطبيق") and extraction.has_text("٤٠٤") and extraction.has_text("E-17")
    assert not extraction.has_text("😡😡") and not extraction.has_text(" ?!… ") and not extraction.has_text("")


# ------------------------------------------------------------------ provenance and existing records
def test_v3_prompt_states_the_clarified_rules():
    """extract-v3 is history now; its file is rendered explicitly (pinned in test_prompt_templates.py)."""
    from tests.test_prompt_templates import render_version
    p = render_version("extract-v3")
    for phrase in ("mentioned only as context is not an aspect",
                   "playback_performance / service_outage", "not a verified outage",
                   "attributes it to the customer", "emoji,\n   punctuation, @user or [link] alone are not evidence",
                   "switching provider", "Never add unstated symptoms,\n   emotions or events",
                   "Keep the subject, unit and approximation", "always when you use a category's",
                   "classification (category and subtype)"):
        assert phrase in p, phrase


@pytest.mark.django_db
def test_current_admission_estimate_fits_the_existing_per_request_input_limit(settings):
    from feedback.services.jobs import per_message_estimate
    est = per_message_estimate("openai")
    assert est["input_tokens"] <= settings.LLM["MAX_INPUT_TOKENS_PER_REQUEST"]


# ------------------------------------------------------------------ UI: paraphrased symptoms vs verbatim evidence
@pytest.mark.django_db
def test_message_page_marks_historical_symptoms_as_paraphrase_not_evidence(client, viewer):
    """extract-v3/v4 results carry model-paraphrased symptoms; the page keeps marking them as not evidence."""
    m = factories.message(text="the app is down again, I cannot play anything and might switch to another service")
    MessageAnalysis.objects.create(
        message=m, provider="openai", model_name="gpt-4o-mini", prompt_version="extract-v3", is_mock=False,
        source="llm", status="succeeded", is_current=True, message_type="complaint", is_complaint=True,
        validated_output={"aspects": [{"category": "playback_performance", "subtype": "service_outage",
                                       "evidence": "the app is down again", "related_symptoms": [
                                           "cannot play anything", "considering switching provider"]}]})
    client.force_login(viewer)
    html = client.get(reverse("message-detail", args=[m.pk])).content.decode()
    assert "Related symptoms (model paraphrase)" in html and "not evidence" in html
    assert "<em>paraphrase:</em> considering switching provider" in html
    assert "verbatim evidence: “the app is down again”" in html

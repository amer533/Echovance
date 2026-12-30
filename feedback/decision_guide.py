"""Annotation / decision guide (version guide-v1): ONE source shared by the extract-v5 prompt, the reviewer help on
the observation review pages and the tests (tests/test_decision_guide.py).

Each rule has a short `prompt` text (rendered into prompts/extract-v5.md, so the prompt hash pins it) and a
`reviewer` text shown to people reviewing observations. All examples are INVENTED; none comes from the
dataset (development or held-out split), which tests/test_prompt_templates.py and services/split_guard.py enforce.
Changing any text here changes the rendered extract-v5 prompt: create a new prompt/guide version instead.
"""
from __future__ import annotations

from dataclasses import dataclass

GUIDE_VERSION = "guide-v1"


@dataclass(frozen=True)
class Rule:
    code: str
    title: str
    prompt: str
    reviewer: str


RULES: tuple[Rule, ...] = (
    Rule("failure_question", "A question that reports a failure is a complaint",
         "A question that reports a failure the customer experienced is a complaint (\"why does my queue reset "
         "every time?\"); a neutral how-to, capability or release-date question is a question.",
         "Interrogative wording does not make a reported failure a question. Keep the failure as an observation."),
    Rule("complaint_vs_request", "Dissatisfaction vs. new functionality",
         "Dissatisfaction with existing behaviour (broken, removed, changed, wrong) is a complaint; a request for "
         "something new that was never offered is a feature_request, even when worded emotionally. If a message "
         "has both, message_type is complaint and the request stays its own observation.",
         "Precedence: complaint > feature_request > question. A mixed message keeps one primary type, but every "
         "independently supported observation is kept."),
    Rule("one_per_problem", "One observation per independent problem or request",
         "One observation per INDEPENDENT problem or request. Consequences of one problem (\"the app won't open, "
         "so I can't change my plan\") are one observation. An explicit money-back request is its own "
         "observation (refund_request) next to the problem that caused it; \"please fix it\" is not.",
         "Do not split one problem into its consequences, or one removal into a complaint plus a request to restore "
         "it. A refund request is separate only when the customer explicitly asks for money back."),
    Rule("context_mentions", "Context is not a failure",
         "A plan, student status, device, price or product mentioned only as context is not an observation unless "
         "the customer states a problem with it.",
         "\"I'm on the family plan and my downloads vanished\" is one library/offline problem, not a family-plan "
         "problem."),
    Rule("support_contact", "Help requests vs. support problems",
         "\"help me\" or \"please fix\" does not show a support problem; use customer_support only when the "
         "customer reports an unanswered contact, an unavailable contact channel or an unhelpful reply.",
         "A plea for help is not evidence of poor support. An unanswered email or chat is."),
    Rule("change_needs_text", "Changes and removals need textual support",
         "ui_change, library_data_loss and service_outage need the customer to say that something was changed, "
         "removed, lost or down; an update mentioned as context is not an unwanted change. A guess (\"is it "
         "down?\") is hedged.",
         "Never infer a cause. An error message the customer saw is an error, not an outage."),
    Rule("missing_context", "Missing context and short reminders",
         "Only the root message is given. Never guess what a [link], image or earlier private message contains. "
         "A bare pointer (\"sent you a DM\") reports nothing: no observation. If a problem is clearly reported but "
         "the text does not say what it is (\"same issue again\"), add one observation with mapping "
         "insufficient_context.",
         "Redacted links and images are unknown, not evidence. Waiting for a reply that the customer states "
         "(\"still no answer to my DM\") is a support observation."),
    Rule("mapping", "Known mapping, taxonomy gap, insufficient context",
         "mapping: known_mapping when a specific subtype fits; taxonomy_gap when the problem is clear but no "
         "specific subtype fits (give the closest category's .other key); insufficient_context when the text does "
         "not support a reliable interpretation (give other_unclear.other).",
         "A gap is a real, intelligible problem without a fitting subtype; keep it for discovery. Insufficient "
         "context is not a confirmed non-complaint."),
)


def rule(code: str) -> Rule:
    return next(r for r in RULES if r.code == code)


def render_for_prompt() -> str:
    return "\n".join(f"- {r.prompt}" for r in RULES)

# Echovance

**From support conversations to decisions a team can review.**

When customers describe the same problem in different ways, support managers need to see what keeps happening, check the evidence and decide who should follow up. Echovance connects those steps in one Django application. A language model proposes findings. The application checks the evidence and counts recurring issues. Managers decide what to do.

[Run the demo](release/DEMO_PLAN.md) · [Local setup](GUIDE.md#quick-start-clean-machine) · [API reference](GUIDE.md#rest-api) · [Evaluation](GUIDE.md#evaluation)

## One conversation, two decisions

Imagine a customer writes *“My card was charged twice and the app keeps closing.”* This is an illustrative example.

1. **Extract.** The model can return two observations, each with its own supporting quote.
2. **Check.** The backend checks the quotes against the source and applies category and acceptance rules. If the billing issue passes but the app issue is ambiguous, only the latter needs review. A matching quote alone cannot prove the interpretation is correct.
3. **Group.** Analysts can trace a recurring issue back to individual messages. Managers review suggested groupings. Trend rules use eligible conversations and report insufficient evidence when coverage is too low.
4. **Act.** A manager can reject a proposed action or approve it, assign an owner and track completion. A later drop in complaints does not by itself prove the action worked.

## How the system fits together

```mermaid
flowchart TD
    A[Conversation import] --> B[Privacy and budget checks]
    B --> C[OpenAI client or offline mock]
    C --> D[Structured observations]
    D --> E{Evidence and policy checks}
    E -->|Uncertain| F[Human review]
    E -->|Accepted| G[Issue groups and trends]
    F -->|Approved| G
    G --> H[Action proposal]
    H --> I{Manager decision}
    I -->|Approve| J[Assign and track]
    I -->|Reject| K[Record reason]
```

| Layer | Responsibility | Code |
|---|---|---|
| Django and REST API | Requests, permissions and review screens | [Web](feedback/web/) · [API](feedback/api/) |
| AI integration | Outbound redaction, versioned prompts, structured responses and provider calls | [AI client and extraction](feedback/ai/) |
| Application services | Evidence checks, review decisions, grouping, trends and approvals | [Services](feedback/services/) |
| PostgreSQL | Conversations, analysis history, issues and tasks | [Models](feedback/models/) |
| Verification | Regression, permission, API and browser tests | [Tests](tests/) |

## Explore without an API key

Use Python 3.12 and PostgreSQL 16. Follow the [setup guide](GUIDE.md#quick-start-clean-machine), then choose a walkthrough in the [demo plan](release/DEMO_PLAN.md).

- **Inspect historical results.** Import the public SpotifyCares sample and the saved Gemini snapshot. It contains 13 analyzed conversations out of 4,000. Open an issue, check its source and follow a task through approval.
- **Try the full workflow offline.** Use the synthetic fixture and mock provider in a separate database. This demonstrates application behavior without sending customer text or incurring API charges.

New live analysis uses the [OpenAI integration](GUIDE.md#openai-integration). It requires separate credentials and budget authorization. Never commit a local environment file or private conversation exports.

## What has been tested

The [October release checks](release/evidence/verification_summary_2026-10-17.txt) recorded 515 passing software tests. The [v5 extraction candidate](CANDIDATE_EXTRACT_V5.md) was tested offline. Model accuracy on independently labeled, held-out conversations has not been established. The historical sample is too small to support weekly trend claims.

[Evaluation method](GUIDE.md#evaluation) · [Trend rules](GUIDE.md#trend-rules) · [Full project structure](GUIDE.md#project-structure)

## Project and data

Developed as the AI Engineering Level 2 capstone at Kernel for AI & Innovation.

The [public sample](data/spotifycares_public/README.md) adapts Stuart Axelbrooke’s [Customer Support on Twitter](https://www.kaggle.com/datasets/thoughtvector/customer-support-on-twitter) under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/). The data notice explains attribution, transformations and residual privacy risks.

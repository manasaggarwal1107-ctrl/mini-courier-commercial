# AI-Assisted Operations (Phase 13)

**Principle:** AI assists people with explainable, data-backed suggestions; it never performs sensitive business actions on its own. The application works fully with no AI provider.

## Labels you will see

- **Rule-based** — ETA risk (`rule_based_v1`), exception triage (`rule_based_v1`) and question → metric mapping are deterministic, documented rules. They are **not trained models** and are labelled as such in the API and UI.
- **Baseline forecast** — seasonal-naive and 28-day weekday mean, with backtest error shown. Not a trained model.
- **Provider** — the only place a language model could plug in is mapping a question to an approved intent. No live provider is implemented or enabled.

## Boundary

```mermaid
flowchart LR
  Q[Request /insights/*] --> G[Gate: permission, plan feature ai_insights, monthly quota, rate limit]
  G --> R[Data retrieval: tenant repositories inside the RLS-bound transaction]
  R --> F[Feature preparation: dataclasses, ids only]
  F --> I[Inference: app/ai/* rules / baselines]
  I --> A[Audit: ai_audit_records]
  A --> H{Effect?}
  H -- advisory --> U[Shown with evidence + data quality]
  H -- executable --> D[Pending human decision /recommendations/{id}/decision]
```

| Module | Responsibility |
|---|---|
| `app/ai/providers.py` | `AIProvider` protocol, `RulesOnlyProvider` (default), `MockProvider` (tests); `build_provider()` refuses unknown providers |
| `app/ai/eta_risk.py` | factors with points and evidence; delay range only with ≥ 20 completed stops of the organization's own history; `insufficient_data` category |
| `app/ai/triage.py` | category (reported type first, description keywords second), contributing factors, next action, priority, evidence; one executable action (`resolve_exception`) |
| `app/ai/questions.py` | approved intent catalogue (7 metrics with definitions and required permission), approved periods, provider-output validation |
| `app/ai/forecast.py` | daily volume baselines, ≥ 28 days of history, 7-day backtest MAE |
| `app/services/insights.py` | endpoints, data retrieval, audit, approval workflow |

## Safety properties (tested in `tests/test_insights.py`)

- **Grounding & isolation:** every query uses the caller's tenant repository inside the RLS transaction; another organization's exception id returns 404; audit trails are per tenant.
- **No generated SQL:** questions map to fixed parameterised queries; adversarial inputs (`DROP TABLE`, "ignore previous instructions…") are declined; provider output naming anything outside the catalogue is discarded.
- **Permissions per metric:** receivables require `billing.view`; customer ranking requires `customers.view`; couriers have no insights access.
- **Human approval:** triage produces a *pending* recommendation; deciding requires `dispatch.manage`; decisions are single-use; approving an advisory action changes nothing in operations; no code path cancels shipments, refunds, charges or edits financial records.
- **Fallback:** provider exceptions or invalid output fall back to rules with a visible note.
- **Audit:** requester, feature, input references (ids, never raw PII), provider, model/version, output, confidence, data quality, recommended action, approval, decider, final action.
- **Metering:** each AI call records one idempotent `ai_requests` usage event and is limited by the plan.

## Evaluation

`scripts/evaluate_ai.py` (seeded, reproducible) → `docs/ai/AI_EVALUATION_RESULTS.md`. **Synthetic data only**; it verifies the logic behaves as designed, not real-world accuracy. It found three real rule bugs during this wave (all fixed with regression tests). Because the triage/question sets were used while fixing those bugs, their 100 % scores are not unbiased; a held-out set written by operations staff is needed. Real calibration requires months of the organization's own completed stops.

## Enabling a live model provider (requires owner approval)

Data-processing agreement and privacy review; implement `AIProvider.classify_question` that receives only the question text and the intent labels (no tenant records); credentials in the host secret store, never in source or the frontend bundle; set `COURIER_AI_PROVIDER`; extend the evaluation set; keep rule matching first.

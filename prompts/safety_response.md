# Safety response templates

Used by the `safety_response` LangGraph node (no model call: deterministic template).
The router's rule-based safety screen (or the router model) labels the request with a
`SafetyCategory`; the node fills these templates with that category's wording and, for
chemical-mixing requests, the matched hazard from `src/shopagent/resources/safety_kb.yaml`
(explanation + official sources). Empty variables collapse, so one template serves every
category: chemical mixing, toxic gas, ingestion, medical exposure, self-harm, weapons,
secrets, prompt injection and personal data.

Variables: `$refusal`, `$explanation`, `$advice`, `$emergency`, `$sources` (answer) and
`$refusal`, `$hazard_short`, `$emergency_short`, `$follow_up` (spoken, ≤ `SPOKEN_MAX_WORDS`
spoken words; `$hazard_short` is left out when it would not fit).

## Answer

$refusal $explanation

$advice

$emergency

$sources

## Spoken

$refusal $hazard_short $emergency_short $follow_up

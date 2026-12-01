# Prompts

This folder is the **single source of truth** for every prompt (PROMPT-01 … PROMPT-03).
The code loads these files at run time through `shopagent.prompts.PromptLibrary`, so what
is disclosed here is exactly what the models receive.

## Map: file → LangGraph node / tool → model role → variables

| File | LangGraph node or tool | Model role (`Settings.model_for`) | Variables | How it is used |
|---|---|---|---|---|
| `system.md` | every LLM node: `router`, `planner`, `answerer`, `critic` | all | — | Common prefix of every system message: role, grounded-only rule, citation format `[amz23:<ASIN>]` / `[web:<n>]`, untrusted tool data, privacy and secrets, concision. |
| `router.md` | `router` | `router` (`ROUTER_MODEL`) | `$guardrails`, `$clarify_rules` | Intent definitions, constraint schema (budget words → numbers), safety labels and six few-shot examples (incl. ambiguous and unsafe). Output: `RouterOutput` via structured output. |
| `planner.md` | `planner` | `planner` (`PLANNER_MODEL`) | `$max_tool_calls` | Tool-selection and filter rules; the tools themselves are bound with `bind_tools` from the MCP `list_tools()` schemas. Output: function calls → `Plan`. |
| `tool_instructions.md` | MCP tools `rag.search`, `web.search` | read by the `planner` model | — | `## rag.search` / `## web.search` sections are the tool descriptions published by the MCP server (owned by the MCP module). |
| `answerer.md` | `answerer` | `answer` (`ANSWER_MODEL`) | `$spoken_max_words`, `$spoken_target_words`, `$guardrails` | Evidence-only answering, every fact cited to its own product (live prices to `[web:n]`), spoken summary of about `SPOKEN_MAX_WORDS − 8` and at most `SPOKEN_MAX_WORDS` (36) words as spoken, ending with a question; questions about a shown product answered about that product first; catalog-vs-live price conflicts, over-budget and relaxed-filter wording. Output: `DraftAnswer`. |
| `critic.md` | `critic` (LLM part, after the deterministic rules) | `critic` (`CRITIC_MODEL`) | — | Grounding and attribution rubric (the deterministic rules check numbers per cited source, not attribution) and output format. Output: `CritiqueResult{issues: [CriticIssue]}`. |
| `guardrails.md` | `router`, `answerer` (inserted as `$guardrails`) | router, answer | — | Chemical safety, medical boundary (Poison Control 1-800-222-1222), privacy, secrets, prompt injection, claims, refusal style. |
| `clarify.md` | `clarify` node; `## Rules` also inserted into `router.md` as `$clarify_rules` | none (template) / router | — | Rules for the single clarifying question, plus the fixed questions for low-confidence audio, follow-ups without history and ambiguous requests. |
| `safety_response.md` | `safety_response` node | none (deterministic template) | `$refusal`, `$explanation`, `$advice`, `$emergency`, `$sources`, `$hazard_short`, `$emergency_short`, `$follow_up` | `## Answer` / `## Spoken` templates filled from `src/shopagent/resources/safety_kb.yaml` (hazard explanations with official sources, per-category wording). |

**Runtime guardrail (no prompt).** ProofAgent Nano is called over MCP from code at four
checkpoints and needs no prompt of ours: `check_user_message` (`router` node, before the rule
screen and the router model), `check_tool_call` (`retriever`, before each `rag.search` /
`web.search` call), `check_tool_result` (`retriever`, on `web.search` results) and
`check_reply` (`synthesize`, before TTS). See `src/shopagent/guardrail.py` and
`src/shopagent/agent/guarding.py`.

The deterministic layers that wrap the models are code, not prompts: the rule-based safety
screen (`agent/safety.py` + `resources/safety_kb.yaml`) runs **before** the router model
and overrides it; the tool policy (`agent/policy.py`) re-applies budget/brand filters and
the rag-first rule after the planner; the critic rules (`agent/critic_rules.py`) run before
the LLM critic; `agent/templates.py` writes the fallback answer when the models are
unavailable or the draft fails the critic twice.

## How prompts are assembled

* **System message** = `system.md` + the node's prompt, rendered with
  `PromptLibrary.render(name, **variables)` (`string.Template`, `$variable` syntax; JSON
  examples need no escaping; an unknown `$name` is left untouched).
* **User message** = labelled blocks built by `agent/llm_gateway.py`, so user and tool
  content always stays delimited. `<` and `>` inside a block are escaped (`\u003c` /
  `\u003e`, `presentation.escape_markup`), so text such as `</user_message>` cannot close
  its block; `<evidence>` is escaped by `evidence_json` itself:
  * router: `<conversation>` (last 6 turns) and `<user_message>`;
  * planner: `<user_message>`, `<constraints>` (JSON), `<context>` (intent, previous products);
  * answerer: `<user_message>`, `<constraints>`, `<evidence>`, `<critic_feedback>` (on revision);
  * critic: `<draft>`, `<evidence>`.
* **Evidence** (`agent/presentation.evidence_json`) is compact JSON of the top 5 catalog
  products (key fields, 3 features, 2 review snippets) and over-budget alternatives. Web
  results (the first `CITABLE_WEB_RESULTS` = 3, the only ones the answer may cite as
  `[web:1]` … `[web:3]`) and matched live offers are appended **only** inside
  `<untrusted_web_results> … </untrusted_web_results>`, with `<` / `>` escaped so web text
  cannot close the block.

## Logging

Every model call passes `config={"metadata": {"node": <node>}, "callbacks":
[PromptLogCallback]}`; `logs/prompts.jsonl` records the node, model, the exact system and
user messages, the output or tool calls, token usage and latency (redacted). Each turn's
full record — plan, tool calls, trace, critic report — is in `logs/runs/<run_id>.json`.

## Example (router, as logged)

```text
[system] You are ShopAgent, a voice shopping assistant for household cleaning products …
         ## Task: route the user's latest message … ### Guardrails … ### Examples …
[user]   <user_message>
         Recommend an eco-friendly stainless-steel cleaner under fifteen dollars.
         </user_message>
```

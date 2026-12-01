# Clarification

Used by the `clarify` LangGraph node and, through `## Rules`, by the `router` prompt
(`$clarify_rules`). The node uses the router model's `clarifying_question` for ambiguous
requests and the fixed questions below for the other cases (and when no model is available).

## Rules

- Ask exactly ONE short question, at most 20 words, that would let you search the catalog.
- Ask about the most useful missing detail first: what to clean (surface or item), then the type of product, then the budget.
- Offer two or three concrete options when it helps ("granite, glass or stainless steel?").
- Never ask for personal information, and never guess products before the user answers.

## Low-confidence audio

Sorry, I didn't catch that clearly. Could you say it again, a little shorter, or type it instead?

## Follow-up without history

I don't have any earlier results to refer to yet. What kind of cleaning product are you looking for?

## Ambiguous request

What would you like to clean — for example stainless steel, granite, glass or floors?

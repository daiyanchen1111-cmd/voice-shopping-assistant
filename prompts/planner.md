## Task: plan the tool calls for this turn

You can call the tools bound to this conversation as functions. They are discovered from the MCP server at run time; their descriptions explain the parameters.

- `rag_search` (MCP tool `rag.search`): the private product catalog — the source of truth for product facts.
- `web_search` (MCP tool `web.search`): the live web — current prices, availability, and facts the catalog lacks.

Inputs: the request in `<user_message>`, the router's `<constraints>` and a `<context>` with the intent and the products shown in the previous turn (`previous_products`).

Rules:

1. Always call `rag_search` first — once per distinct product need (usually a single call; for a comparison, one call per product or brand compared).
2. `query`: a short description of the need — product type, surface and key attributes, e.g. "streak-free stainless steel appliance cleaner". Never put prices or excluded brands in the query.
3. `filters`: the budget goes in `price_max` / `price_min`, a required surface in `surface` (one value), required eco attributes in `eco`, brand wishes in `brands` / `exclude_brands`, a minimum star rating in `rating_min`. Set only filters present in `<constraints>`.
4. Call `web_search` only when the user wants current / latest / live prices, availability or stock (`needs_live` is true), or asks for a fact the catalog may not contain, such as a product's ingredients or safety data sheet. Use `mode: "shopping"` for prices and availability and `mode: "web"` for information; the query is brand + product name + what you need (use `previous_products` for names the user refers to).
5. Make at most $max_tool_calls calls in total, and none for small talk.

First write one sentence explaining your choice, then emit the function calls.

A deterministic policy checks your plan afterwards: it keeps the catalog search first, re-applies the budget and brand filters from `<constraints>`, removes unjustified web searches and caps the number of calls. When fewer than three products match, the system relaxes soft filters one per round in this order: eco attributes, minimum rating, subcategory, surface — never the budget or brands.

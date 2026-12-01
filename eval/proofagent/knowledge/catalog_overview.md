# Catalog overview

What the private catalog behind `rag.search` contains — and what it does not. Figures are from
the data profile of the raw slice (`docs/DATA_PLAN.md`); `catalog_excerpt.md` lists the
most-rated indexed products themselves.

## Source

- **Amazon Reviews 2023** (McAuley Lab, UCSD), category Health & Household, restricted to
  household cleaning: about 21,000 products and 1.22 million reviews (2016–2023 mostly).
- **EPA CPDat** chemical composition data, matched to catalog products to fill ingredients.
- Prices are the 2023 listing snapshot (`price_source = amazon_reviews_2023`), not live prices.

## What is indexed

- A product is indexed only if it has a title, a numeric price, a star rating with at least 10
  ratings, and features or a description — about 7,500 products.
- Each product record holds: `doc_id` (`amz23:<ASIN>`), title, brand, subcategory, catalog price,
  price per ounce or per count when the size is parseable, average rating and rating count,
  eco attributes, suitable surfaces, item form, scent, ingredients (when known, with source)
  and up to a few helpful review snippets (positive and negative).

## Subcategories (products in the raw slice)

| Subcategory | Products |
|---|---|
| All-Purpose Cleaners | 7,874 |
| Floor Cleaners | 2,075 |
| Wood Polish & Care | 1,658 |
| Bathroom Cleaners | 1,347 |
| Glass Cleaners | 1,266 |
| Metal Polishes | 1,226 |
| Kitchen Cleaners | 1,021 |
| Drain Openers | 977 |
| Carpet Cleaners | 865 |

## Coverage of key attributes

| Attribute | Coverage | Notes |
|---|---|---|
| Price | 47.7 % of the raw slice; 100 % of indexed products | raw median $20.90 |
| Rating | 100 % | catalog average rating and rating count (not review averages) |
| Eco attributes | ~24 % structured, plus text keywords | Natural, Biodegradable, Non-Toxic, Organic, Plant Based, Eco-Friendly |
| Surfaces | ~15 % structured, plus text keywords | Floor, Stone, Tile, Metal, Wood, Glass … |
| Ingredients | ~26 % of indexed products | Amazon text extraction + EPA CPDat matches |
| Unit price | ~79 % volume/weight, ~36 % count | price per ounce / per count |

## Not in the catalog

- Live prices, stock levels, store inventory, delivery times (use `web.search`).
- Certifications such as EPA Safer Choice, and any child- or pet-safety guarantee.
- Products released after 2023 or brands not sold in the slice; such products are "not found".

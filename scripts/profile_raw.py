"""Profile the raw Amazon Product Dataset 2020 CSV.

Usage: python scripts/profile_raw.py data/raw/amazon_product_2020_10k.csv
Prints shape, per-column fill rate, top-level category distribution,
and candidate household-cleaning slice sizes.
"""

import sys

import pandas as pd

CLEANING_KEYWORDS = "|".join(
    (
        r"\bcleaner\b",
        r"\bcleaning\b",
        "detergent",
        "disinfect",
        "stainless steel cleaner",
        "polish",
        "degreaser",
        "wipes",
    )
)


def fill_rate(df: pd.DataFrame) -> pd.Series:
    """Return the percentage of non-null, non-blank values per column, highest first."""
    filled = df.apply(lambda col: col.notna() & (col.astype(str).str.strip() != ""))
    return (filled.mean() * 100).round(1).sort_values(ascending=False)


def main(path: str) -> None:
    df = pd.read_csv(path)
    print(f"shape: {df.shape}")
    print("\n== fill rate (%) ==")
    print(fill_rate(df).to_string())

    cat = df["Category"].fillna("")
    top = cat.str.split("|").str[0].str.strip()
    print("\n== top-level category ==")
    print(top.value_counts().head(25).to_string())

    second = cat.str.split("|").apply(
        lambda parts: " | ".join(x.strip() for x in parts[:2]) if len(parts) >= 2 else parts[0]
    )
    print("\n== top 40 level-2 categories ==")
    print(second.value_counts().head(40).to_string())

    print("\n== categories mentioning clean / household / home ==")
    mask = cat.str.contains(r"clean|household|laundry|janitorial", case=False, regex=True)
    print(f"rows: {mask.sum()}")
    print(cat[mask].value_counts().head(30).to_string())

    text = (df["Product Name"].fillna("") + " " + df["About Product"].fillna("")).str.lower()
    keyword_mask = text.str.contains(CLEANING_KEYWORDS, regex=True)
    print(f"\n== rows whose title/about mention cleaning keywords: {keyword_mask.sum()} ==")
    print(top[keyword_mask].value_counts().head(15).to_string())

    print("\n== price columns sample ==")
    for col in ["Selling Price", "List Price"]:
        print(col, df[col].dropna().head(8).tolist())
    price = (
        df["Selling Price"].astype(str).str.extract(r"\$?([\d,]+\.?\d*)")[0].str.replace(",", "")
    )
    price = pd.to_numeric(price, errors="coerce")
    print(
        "parsable Selling Price:",
        price.notna().sum(),
        " describe:\n",
        price.describe().round(2).to_string(),
    )

    print("\n== text columns that may hide rating/ingredients ==")
    for col in ["Product Specification", "Technical Details", "Product Details", "About Product"]:
        values = df[col].fillna("")
        n_rating = values.str.contains(r"star|rating", case=False).sum()
        n_ingredient = values.str.contains("ingredient", case=False).sum()
        print(f"{col}: 'rating/stars' mention={n_rating}, 'ingredient' mention={n_ingredient}")


if __name__ == "__main__":
    main(sys.argv[1])

"""Independent answer key for held-out v3: plain pandas + numpy, no agent code."""
import json
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
P = pd.read_csv(ROOT / "data/iowa_2025_20_stores_prepared.csv", dtype=str, keep_default_na=False, na_values=[""])
for c in ("sales_dollars", "sales_bottles", "sales_liters", "state_bottle_retail"):
    P[c] = pd.to_numeric(P[c])
P["ordered_on"] = pd.to_datetime(P["ordered_on"])
q, m = P.ordered_on.dt.quarter, P.ordered_on.dt.month
top = lambda df, by, col, n, asc=False: {str(k): round(float(v), 2) for k, v in
                                         df.groupby(by)[col].sum().sort_values(ascending=asc).head(n).items()}
out = {
    "W01_top_category_bottles_Mar": top(P[m == 3], "category_name", "sales_bottles", 2),
    "W02_top5_vendors_dollars_H2": top(P[m >= 7], "vendor_name", "sales_dollars", 6),
    "W03_polk_liters_Q3_Q4": [round(P.loc[(P.county_name == "POLK") & (q == 3), "sales_liters"].sum(), 2),
                              round(P.loc[(P.county_name == "POLK") & (q == 4), "sales_liters"].sum(), 2)],
    "W06_dollars_Jan_Dec": [round(P.loc[m == 1, "sales_dollars"].sum(), 2), round(P.loc[m == 12, "sales_dollars"].sum(), 2)],
    "W07_store4131_bottles_2025": round(P.loc[P.store_no == "4131", "sales_bottles"].sum(), 2),
    "W09_total_dollars": round(P.sales_dollars.sum(), 2),
    "W11_lowest_county_liters": top(P, "county_name", "sales_liters", 2, asc=True),
    "W14_Q4_dollars_liters_ratio": [round(P.loc[q == 4, "sales_dollars"].sum(), 2), round(P.loc[q == 4, "sales_liters"].sum(), 2),
                                    round(P.loc[q == 4, "sales_dollars"].sum() / P.loc[q == 4, "sales_liters"].sum(), 2)],
    "W15_top3_county_dollars_2025": top(P, "county_name", "sales_dollars", 3),
    "W15_top3_county_liters_2025": top(P, "county_name", "sales_liters", 3),
    "W15_top3_county_liters_Q4": top(P[q == 4], "county_name", "sales_liters", 3),
}
a, b = P[q == 1].groupby("store_no").sales_dollars.sum(), P[q == 2].groupby("store_no").sales_dollars.sum()
ch = (b - a).sort_values(ascending=False)
pct = ((b / a - 1) * 100).sort_values(ascending=False)
out["W04_top_abs_increase_Q1_Q2"] = {str(k): round(float(v), 2) for k, v in ch.head(2).items()}
out["W04_top_pct_increase_Q1_Q2"] = {str(k): round(float(v), 2) for k, v in pct.head(2).items()}
vod = P[(q == 2) & P.category_name.str.contains("VODKA", na=False)]
out["W12_top_store_bottles_all_vodka_Q2"] = top(vod, "store_no", "sales_bottles", 2)
out["W12_top_store_bottles_AMERICAN_VODKAS_only_Q2"] = top(vod[vod.category_name == "AMERICAN VODKAS"], "store_no", "sales_bottles", 2)
it = P[(P.item_no == "65013") & (m <= 6) & P.state_bottle_retail.notna() & (P.state_bottle_retail > 0) & (P.sales_bottles > 0)]
if it.state_bottle_retail.nunique() >= 2 and len(it) >= 30:
    s, i = np.polyfit(it.state_bottle_retail, it.sales_bottles, 1)
    out["W10_item65013_H1"] = {"n": len(it), "distinct_prices": int(it.state_bottle_retail.nunique()), "slope": round(s, 4),
                               "r2": round(float(np.corrcoef(it.state_bottle_retail, it.sales_bottles)[0, 1] ** 2), 6)}
else:
    out["W10_item65013_H1"] = {"n": len(it), "distinct_prices": int(it.state_bottle_retail.nunique()), "gate": "fails"}
print(json.dumps(out, indent=1, default=float))

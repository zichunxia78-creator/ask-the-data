"""Independent answer key for held-out v2: plain pandas, no agent code."""
import json
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
rd = lambda f: pd.read_csv(ROOT / "data" / f, dtype=str, keep_default_na=False, na_values=[""])
P, R = rd("iowa_2025_20_stores_prepared.csv"), rd("iowa_2025_20_stores.csv")
for d in (P, R):
    for c in ("sales_dollars", "sales_bottles", "sales_liters"):
        d[c] = pd.to_numeric(d[c])
    d["ordered_on"] = pd.to_datetime(d["ordered_on"])
q, m = P.ordered_on.dt.quarter, P.ordered_on.dt.month
top = lambda df, by, col, n: {k: round(v, 2) for k, v in df.groupby(by)[col].sum().sort_values(ascending=False).head(n).items()}
out = {
    "V02_top3_stores_bottles_Q1": top(P[q == 1], "store_no", "sales_bottles", 4),
    "V02_top3_stores_dollars_Q1": top(P[q == 1], "store_no", "sales_dollars", 4),
    "V03_top_county_bottles_Q1": top(P[q == 1], "county_name", "sales_bottles", 2),
    "V06_dollars_May2025": round(P.loc[m == 5, "sales_dollars"].sum(), 2),
    "V07_store4131_liters_Q4": round(P.loc[(P.store_no == "4131") & (q == 4), "sales_liters"].sum(), 2),
    "V08_dollars_Jan2025": round(P.loc[m == 1, "sales_dollars"].sum(), 2),
    "V12_raw_total_dollars": round(R.sales_dollars.sum(), 2),
    "V12_raw_exact_duplicates": int(R.duplicated().sum()),
}
st = P.groupby("store_no").sales_dollars.sum().sort_values(ascending=False)
out["V13_top5_share_pct"] = round(st.head(5).sum() / st.sum() * 100, 2)
out["V13_top5_dollars_and_total"] = [round(st.head(5).sum(), 2), round(st.sum(), 2)]
vq2 = P[q == 2]
out["V15_top_vendor_liters_Q2"] = {f"{k[0]} {k[1]}": round(v, 2) for k, v in vq2.groupby(["vendor_number", "vendor_name"]).sales_liters.sum().sort_values(ascending=False).head(2).items()}
out["V15_top_vendor_bottles_Q2"] = {f"{k[0]} {k[1]}": round(v, 2) for k, v in vq2.groupby(["vendor_number", "vendor_name"]).sales_bottles.sum().sort_values(ascending=False).head(2).items()}
print(json.dumps(out, indent=1))

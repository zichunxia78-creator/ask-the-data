"""Independent answer key for the held-out set: plain pandas on the CSV files.
Deliberately does NOT import agent/ code, so a bug there cannot hide here."""
import json
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
rd = lambda f: pd.read_csv(ROOT / "data" / f, dtype=str, keep_default_na=False, na_values=[""])
P, R = rd("iowa_2025_20_stores_prepared.csv"), rd("iowa_2025_20_stores.csv")
for d in (P, R):
    for c in ("sales_dollars", "sales_bottles", "sales_liters", "state_bottle_retail", "state_bottle_cost"):
        d[c] = pd.to_numeric(d[c])
    d["ordered_on"] = pd.to_datetime(d["ordered_on"])
q = P.ordered_on.dt.quarter
m = P.ordered_on.dt.month
out = {}
out["H02_bottles_2025Q3"] = float(P.loc[q == 3, "sales_bottles"].sum())
h1 = P[m <= 6].groupby("county_name").sales_liters.sum().sort_values(ascending=False)
out["H03_top3_counties_liters_H1"] = {k: round(v, 2) for k, v in h1.head(4).items()}
s = P[P.store_no == "4131"]
out["H04_store4131_dollars_Mar"] = round(s.loc[s.ordered_on.dt.month == 3, "sales_dollars"].sum(), 2)
out["H04_store4131_dollars_Apr"] = round(s.loc[s.ordered_on.dt.month == 4, "sales_dollars"].sum(), 2)
out["H05_dollars_Dec2025"] = round(P.loc[m == 12, "sales_dollars"].sum(), 2)
out["H06_distinct_invoices"] = int(P.invoice_id.nunique())
out["H07_missing_prices"] = {c: int(P[c].isna().sum()) for c in ("state_bottle_cost", "state_bottle_retail")}
it = P[(P.item_no == "65013") & P.state_bottle_retail.notna() & (P.state_bottle_retail > 0) & (P.sales_bottles > 0)]
slope, icpt = np.polyfit(it.state_bottle_retail, it.sales_bottles, 1)
r2 = np.corrcoef(it.state_bottle_retail, it.sales_bottles)[0, 1] ** 2
out["H09_item65013"] = {"n": len(it), "slope": round(slope, 4), "r2": round(r2, 6),
                        "distinct_prices": int(it.state_bottle_retail.nunique())}
out["H11_raw_exact_duplicates"] = int(R.duplicated().sum())
out["H11_dollars_raw_vs_prepared"] = [round(R.sales_dollars.sum(), 2), round(P.sales_dollars.sum(), 2)]
neg = P[P.sales_dollars < 0]
out["H14_negative_dollar_rows"] = [len(neg), round(neg.sales_dollars.sum(), 2)]
qd = P.groupby(q).sales_dollars.sum()
out["H15_dollars_Q2_Q3_pct"] = [round(qd[2], 2), round(qd[3], 2), round((qd[3] / qd[2] - 1) * 100, 2)]
print(json.dumps(out, indent=1))

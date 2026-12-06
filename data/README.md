# Data

Real public records: Iowa Department of Revenue, Alcohol Operations Bureau, **Iowa Liquor Sales, 2025**
(retrieved 2026-11-15), licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

- Catalog: https://data.iowa.gov/catalog/dataset/1262
- Federal catalog: https://catalog.data.gov/dataset/iowa-liquor-sales-2025

The files here are a 20-store teaching subset of that dataset (all 2025 records for 20 stores that
appear in all 12 months, chosen deterministically by hash). Rows and values are unchanged except:

- `iowa_2025_20_stores.csv`: filtered to the 20 stores and sorted;
- `iowa_2025_20_stores_prepared.csv`: the same rows with exact duplicate rows removed.

The data shows state sales to licensed retailers (procurement). It is not consumer sales, retail
prices, profit or inventory, and the 20 stores are not a representative sample of Iowa.

# tarkov-prices-sync

Scheduled job that reads the public item data from [tarkov.dev](https://tarkov.dev) (json.tarkov.dev),
keeps only flea market prices (PVP / PVE / season averages, offer counts, last low price) and uploads
one small `prices.json` for the Tarkov guide at tarkov.aquapado.com.

- `refresh_prices.py` — collector (also run on a PC during the day)
- `.github/workflows/collect.yml` — runs 3 times a night (22:07, 02:07, 06:07 KST)

Price data © tarkov.dev contributors. Not affiliated with Battlestate Games.

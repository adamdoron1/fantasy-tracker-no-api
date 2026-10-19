# CLAUDE.md

Fantasy basketball tracker that reads Yahoo league pages through a Chrome
extension (the Yahoo API is closed). See README.md for the flow.

- Python: `uv sync`, run with `uv run ftna` (FastAPI, port 8300). Package in `src/ftna/`.
- Frontend: vanilla JS Vite app in `frontend/` (`npm run dev`, proxies `/api` to 8300).
- Extension: `extension/` (MV3). The worker fetches Yahoo pages; the backend decides which (`crawl.py`).
- All stats logic is reused from `../fantasy-basketball-tracker` (editable dependency);
  `scraped_league.py` mimics the `yahoo_fantasy_api` League methods that code calls.
- Parser fixes: look at `data/raw/*.html` and adjust `yahoo_pages.py`.
- pandas is pinned to 2.x to match the tracker.

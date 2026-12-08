# home_projects

## home-dash — wall-tablet dashboard (clock, weather, team scores)

Static site on GitHub Pages: https://cmlp935161.github.io/home_projects/

- `home-dash/build_data.py` — stdlib-only Python 3.12 (no pip deps). Fetches
  weather (NWS + Open-Meteo), sunrise/sunset, air quality and ESPN schedules/
  scoreboards, then writes `home-dash/site/data.json`. Every fetch is wrapped so
  a failure yields `null`/"Unavailable" instead of crashing. Teams, location and
  time zone are constants at the top of the file.
- `home-dash/site/` — the pages only read `data.json`:
  - `index.html` main dashboard, `scores.html` scores, `room.html` weather only.
    All share `app.js` and `style.css` and pick a layout from `<body class>`.
  - `app.js` is **ES5 on purpose** (older Amazon Fire tablets): no `let`/`const`,
    arrow functions, template literals, `fetch`, Promises or classes. Use `var`
    and `XMLHttpRequest`.
  - While a game is live the tablet polls ESPN directly (`?poll=N` seconds,
    default 30) and when `data.json` is >20 min stale.
  - Fire 7 pages target a 1024x600 viewport.
  - Weather icons are original flat SVGs in `app.js` (no emoji, no third-party icon art).
- `home-dash/notes.txt` — up to 5 plain lines shown at the bottom of the page.
  The site is public: nothing private goes here.

## Build / deploy
- `.github/workflows/home-dash.yml` runs every 15 min, on push to `main` under
  `home-dash/**`, and on manual dispatch: runs `build_data.py`, cache-busts
  `app.js`/`style.css` with the run id, and deploys `home-dash/site` to Pages.
- `data.json` is generated; it is gitignored and must not be committed.

## Local testing
```
cd home-dash && python3 build_data.py      # writes site/data.json
python3 -m http.server -d site 8000        # open http://localhost:8000/
```
In Claude Code cloud sessions the weather/ESPN hosts are usually blocked by the
network policy, so the build produces a mostly-"Unavailable" data.json; that is
expected, not a bug. Check pages at 1024x600 with Playwright when changing layout.

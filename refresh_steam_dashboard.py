#!/usr/bin/env python3
"""
Cloud-Hardened, Zero-External-Link, Sub-18 Steam Dashboard Generator
Paced gently for GitHub Actions IPs, blocks all 18+ / Mature ratings and
descriptors, and outputs a self-contained HTML file with zero external links.
"""

import argparse
import concurrent.futures
import datetime
import html
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

MOST_PLAYED_URL = "https://api.steampowered.com/ISteamChartsService/GetMostPlayedGames/v1/"
CURRENT_PLAYERS_URL = "https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/?appid={appid}"
FEATURED_CATEGORIES_URL = "https://store.steampowered.com/api/featuredcategories/?cc={cc}&l=english"
APP_DETAILS_URL = "https://store.steampowered.com/api/appdetails?appids={appid}&cc={cc}&l=english"

# Block all 5 Steam mature/violence/sexual content descriptors
BLOCKED_DESCRIPTOR_IDS = {1, 2, 3, 4, 5}

BLOCKED_KEYWORDS = (
    "nsfw", "hentai", "sex", "porn", "xxx", "erotic", "nude", "nudity",
    "waifu", "brothel", "harem", "succubus", "lewd", "stripper", "fetish",
    "18+", "uncensored", "ecchi", "futanari", "milf", "lust"
)

USER_AGENT = "SafeSteamDashboard/1.2 (GitHub Pages Static Generator)"


def fetch_json(url: str, timeout: int = 15, retries: int = 3) -> dict:
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data if isinstance(data, dict) else {}
        except urllib.error.HTTPError as err:
            last_err = err
            if err.code in (429, 502, 503) and attempt < retries:
                # Longer backoff so Steam's rate-limit bucket clears cleanly
                time.sleep(4.0 * (attempt + 1))
                continue
            raise
        except Exception as err:
            last_err = err
            if attempt < retries:
                time.sleep(2.0)
                continue
            raise
    raise RuntimeError(f"Failed fetching {url}: {last_err}")


def has_blocked_keyword(text: str) -> bool:
    if not text:
        return False
    lowered = text.lower()
    for word in BLOCKED_KEYWORDS:
        if word in ("nsfw", "hentai", "xxx", "18+") and word in lowered:
            return True
        if re.search(rf"\b{re.escape(word)}\b", lowered):
            return True
    return False


def format_price_from_cents(cents, currency: str, is_free: bool = False) -> str:
    if is_free or cents == 0:
        return "Free"
    if cents is None:
        return "TBA"
    symbols = {"GBP": "£", "USD": "$", "EUR": "€"}
    symbol = symbols.get(currency, f"{currency} ")
    return f"{symbol}{cents / 100:.2f}"


def inspect_and_enrich_app(appid: int, cc: str) -> dict | None:
    """
    Fetches metadata and live player counts for a single AppID.
    Fully wrapped against quirky Steam JSON structures and rate limits.
    """
    time.sleep(0.4)  # Gentle pacing (~2-3 req/sec across 2 workers) to avoid HTTP 429
    try:
        raw = fetch_json(APP_DETAILS_URL.format(appid=appid, cc=cc))
        entry = raw.get(str(appid))
        if not isinstance(entry, dict) or not entry.get("success"):
            return None

        data = entry.get("data")
        if not isinstance(data, dict):
            return None

        name = str(data.get("name") or "").strip()
        if not name or has_blocked_keyword(name):
            return None

        # 1. Block all mature/violent/adult content descriptors
        descriptors = data.get("content_descriptors")
        if isinstance(descriptors, dict):
            desc_ids = set(descriptors.get("ids") or [])
            if desc_ids & BLOCKED_DESCRIPTOR_IDS:
                return None
            notes = str(descriptors.get("notes") or "")
            if has_blocked_keyword(notes):
                return None

        # 2. Block any app with a Steam required_age of 17+ / 18+
        raw_age_str = re.sub(r"[^\d]", "", str(data.get("required_age") or "0"))
        if raw_age_str and int(raw_age_str) >= 17:
            return None

        # 3. Block official PEGI 18 / ESRB Mature (M) & Adults Only (AO) ratings
        ratings = data.get("ratings")
        if isinstance(ratings, dict):
            for board_info in ratings.values():
                if not isinstance(board_info, dict):
                    continue
                rating_val = str(board_info.get("rating") or "").strip().upper()
                if rating_val in {"18", "M", "AO", "R18", "18+", "MA15+", "R"}:
                    return None
                board_age_str = re.sub(r"[^\d]", "", str(board_info.get("required_age") or "0"))
                if board_age_str and int(board_age_str) >= 17:
                    return None

        short_desc = html.unescape(re.sub(r"<[^>]+>", "", str(data.get("short_description") or ""))).strip()
        if has_blocked_keyword(short_desc):
            return None

        # Fetch live concurrent player count (separate lightweight endpoint)
        current_players = 0
        try:
            p_raw = fetch_json(CURRENT_PLAYERS_URL.format(appid=appid), retries=1)
            current_players = int((p_raw.get("response") or {}).get("player_count", 0))
        except Exception:
            current_players = 0

        # Format regional price
        is_free = bool(data.get("is_free"))
        price_overview = data.get("price_overview")
        if is_free:
            price_str = "Free"
            discount_pct = 0
        elif isinstance(price_overview, dict) and price_overview:
            price_str = price_overview.get("final_formatted") or format_price_from_cents(
                price_overview.get("final"), price_overview.get("currency", "GBP")
            )
            discount_pct = int(price_overview.get("discount_percent", 0))
        else:
            price_str = "N/A"
            discount_pct = 0

        genres_raw = data.get("genres")
        genres = [
            g.get("description") for g in (genres_raw if isinstance(genres_raw, list) else [])
            if isinstance(g, dict) and g.get("description")
        ]

        platforms_raw = data.get("platforms")
        platforms_dict = platforms_raw if isinstance(platforms_raw, dict) else {}
        platforms = [
            label for key, label in (("windows", "Windows"), ("mac", "macOS"), ("linux", "Linux"))
            if platforms_dict.get(key)
        ]

        release_raw = data.get("release_date")
        release_date = (release_raw.get("date") if isinstance(release_raw, dict) else None) or "Unknown"

        devs_raw = data.get("developers")
        developers = ", ".join(str(d) for d in devs_raw) if isinstance(devs_raw, list) and devs_raw else "Unknown"

        return {
            "appid": int(appid),
            "name": name,
            "current_players": current_players,
            "price": price_str,
            "discount_pct": discount_pct,
            "genres": genres[:4],
            "platforms": platforms,
            "release_date": release_date,
            "developers": developers,
            "short_desc": short_desc[:260] + ("…" if len(short_desc) > 260 else ""),
        }
    except Exception as exc:
        print(f"  Skipped AppID {appid}: {exc}")
        return None


def collect_steam_data(cc: str, limit: int = 15) -> dict:
    print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] Querying official Steam Charts & Storefront APIs...")

    # 1. Scan deeper into Most Played (top 55) since 18+ shooters are filtered out
    ranks_raw = {}
    try:
        mp_json = fetch_json(MOST_PLAYED_URL)
        ranks_list = (mp_json.get("response") or {}).get("ranks") or []
        for item in ranks_list[:55]:
            aid = item.get("appid")
            if aid:
                ranks_raw[int(aid)] = {
                    "rank": int(item.get("rank", 0)),
                    "peak_24h": int(item.get("peak_in_game", 0)),
                }
    except Exception as exc:
        print(f"  Warning: MostPlayed endpoint error: {exc}")

    # 2. Storefront Featured Categories
    cat_json = {}
    try:
        cat_json = fetch_json(FEATURED_CATEGORIES_URL.format(cc=cc))
    except Exception as exc:
        print(f"  Warning: FeaturedCategories endpoint error: {exc}")

    def extract_cat_items(cat_key: str, max_items: int = 18) -> list[dict]:
        sec = cat_json.get(cat_key)
        items = (sec.get("items") if isinstance(sec, dict) else None) or []
        seen = set()
        clean = []
        for it in items:
            if not isinstance(it, dict):
                continue
            aid = it.get("id")
            name = str(it.get("name") or "").strip()
            if not aid or aid in seen or has_blocked_keyword(name):
                continue
            seen.add(aid)
            clean.append(it)
            if len(clean) >= max_items:
                break
        return clean

    specials_candidates = extract_cat_items("specials", 16)
    topsellers_candidates = extract_cat_items("top_sellers", 16)
    newreleases_candidates = extract_cat_items("new_releases", 14)

    # Deduplicate AppIDs and inspect gently with 2 workers
    candidate_ids = set(list(ranks_raw.keys())[:32])
    for group in (specials_candidates, topsellers_candidates, newreleases_candidates):
        for it in group[:12]:
            candidate_ids.add(int(it["id"]))

    print(f"  Inspecting & 18+ filtering {len(candidate_ids)} unique AppIDs (gentle cloud pacing)...")
    verified_apps: dict[int, dict] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        future_map = {pool.submit(inspect_and_enrich_app, aid, cc): aid for aid in candidate_ids}
        for future in concurrent.futures.as_completed(future_map):
            result = future.result()
            if result:
                verified_apps[result["appid"]] = result

    most_played = []
    for aid, rinfo in sorted(ranks_raw.items(), key=lambda kv: kv[1]["rank"]):
        app = verified_apps.get(aid)
        if not app:
            continue
        entry = dict(app)
        entry["rank"] = rinfo["rank"]
        entry["peak_24h"] = max(rinfo["peak_24h"], app["current_players"])
        most_played.append(entry)
        if len(most_played) >= limit:
            break

    top_sellers = []
    for it in topsellers_candidates:
        app = verified_apps.get(int(it["id"]))
        if app:
            top_sellers.append(app)
        if len(top_sellers) >= limit:
            break

    specials = []
    for it in specials_candidates:
        app = verified_apps.get(int(it["id"]))
        if not app:
            continue
        entry = dict(app)
        if entry["discount_pct"] == 0 and it.get("discount_percent"):
            entry["discount_pct"] = int(it["discount_percent"])
        specials.append(entry)
        if len(specials) >= limit:
            break

    new_releases = []
    for it in newreleases_candidates:
        app = verified_apps.get(int(it["id"]))
        if app:
            new_releases.append(app)
        if len(new_releases) >= 8:
            break

    return {
        "updated_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "region": cc.upper(),
        "inspected_count": len(candidate_ids),
        "approved_count": len(verified_apps),
        "filtered_out_count": len(candidate_ids) - len(verified_apps),
        "most_played": most_played,
        "top_sellers": top_sellers,
        "specials": specials,
        "new_releases": new_releases,
        "catalog": {str(k): v for k, v in verified_apps.items()},
    }


def render_locked_html(payload: dict, browser_refresh_seconds: int = 900) -> str:
    safe_json = json.dumps(payload).replace("</", "<\\/")

    def build_most_played_rows(items: list[dict]) -> str:
        if not items:
            return '<tr><td colspan="4">No sub-18 titles matched in this sample.</td></tr>'
        rows = []
        for g in items:
            rows.append(
                f'<tr class="game-row" tabindex="0" role="button" data-appid="{g["appid"]}" '
                f'aria-label="Inspect details for {html.escape(g["name"])}">'
                f'<td class="muted">#{g["rank"]}</td>'
                f'<td><span class="game-title">{html.escape(g["name"])}</span>'
                f'<span class="appid-tag">AppID {g["appid"]}</span></td>'
                f'<td class="num stat-green">{g["current_players"]:,}</td>'
                f'<td class="num">{g["peak_24h"]:,}</td>'
                f'</tr>'
            )
        return "\n".join(rows)

    def build_store_rows(items: list[dict], show_discount: bool = False) -> str:
        if not items:
            return '<tr><td colspan="3">No sub-18 titles matched in this sample.</td></tr>'
        rows = []
        for g in items:
            badge = (
                f'<span class="discount-pill">-{g["discount_pct"]}%</span> '
                if show_discount and g["discount_pct"] > 0 else ""
            )
            rows.append(
                f'<tr class="game-row" tabindex="0" role="button" data-appid="{g["appid"]}" '
                f'aria-label="Inspect details for {html.escape(g["name"])}">'
                f'<td><span class="game-title">{html.escape(g["name"])}</span>'
                f'<span class="appid-tag">AppID {g["appid"]}</span></td>'
                f'<td class="num">{g["current_players"]:,}</td>'
                f'<td class="num">{badge}{html.escape(g["price"])}</td>'
                f'</tr>'
            )
        return "\n".join(rows)

    def build_release_cards(items: list[dict]) -> str:
        if not items:
            return '<div class="release-card"><p class="muted">No filtered releases found.</p></div>'
        cards = []
        for g in items:
            genres_txt = " · ".join(g["genres"][:2]) if g["genres"] else "Steam App"
            cards.append(
                f'<div class="release-card game-row" tabindex="0" role="button" data-appid="{g["appid"]}">'
                f'<div class="release-meta">{html.escape(genres_txt)}</div>'
                f'<div class="release-name">{html.escape(g["name"])}</div>'
                f'<div class="release-bottom">'
                f'<span>{g["current_players"]:,} playing</span>'
                f'<strong>{html.escape(g["price"])}</strong>'
                f'</div>'
                f'</div>'
            )
        return "\n".join(cards)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; connect-src 'none'; form-action 'none'; frame-src 'none'; base-uri 'none';">
  <meta name="referrer" content="no-referrer">
  <meta http-equiv="refresh" content="{browser_refresh_seconds}">
  <title>SteamDB (Under-18 Sanitized Live Monitor)</title>
  <style>
    :root {{
      --bg-dark: #11161d;
      --bg-panel: #1a222d;
      --bg-panel-alt: #212b38;
      --bg-hover: #293647;
      --border: #2e3b4e;
      --text-main: #e6ebf2;
      --text-muted: #94a3b8;
      --accent: #66c0f4;
      --green: #a3cf06;
      --discount-bg: #4c6b22;
      --discount-text: #beee11;
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg-dark);
      color: var(--text-main);
      line-height: 1.5;
    }}
    header {{
      background: #161c24;
      border-bottom: 1px solid var(--border);
      position: sticky;
      top: 0;
      z-index: 50;
    }}
    .header-inner {{
      max-width: 1260px;
      margin: 0 auto;
      padding: 0.85rem 1.25rem;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 1rem;
    }}
    .brand {{
      display: flex;
      align-items: center;
      gap: 0.65rem;
      font-weight: 700;
      font-size: 1.15rem;
      color: #fff;
    }}
    .lock-pill {{
      font-size: 0.72rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      background: rgba(163, 207, 6, 0.16);
      color: var(--green);
      border: 1px solid rgba(163, 207, 6, 0.4);
      padding: 0.15rem 0.55rem;
      border-radius: 999px;
    }}
    .tab-bar {{ display: flex; flex-wrap: wrap; gap: 0.45rem; }}
    .tab-btn {{
      background: transparent;
      color: var(--text-muted);
      border: 1px solid transparent;
      padding: 0.4rem 0.8rem;
      border-radius: 6px;
      font-size: 0.88rem;
      font-weight: 600;
      cursor: pointer;
    }}
    .tab-btn:hover {{ color: #fff; background: var(--bg-panel); }}
    .tab-btn.active {{ color: #fff; background: var(--bg-panel-alt); border-color: var(--border); }}
    .hero {{
      background: linear-gradient(180deg, #1a2430 0%, var(--bg-dark) 100%);
      border-bottom: 1px solid var(--border);
      padding: 1.5rem 1.25rem;
    }}
    .hero-inner {{
      max-width: 1260px;
      margin: 0 auto;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 1rem;
    }}
    .hero h1 {{ font-size: 1.45rem; color: #fff; margin-bottom: 0.2rem; }}
    .hero p {{ font-size: 0.88rem; color: var(--text-muted); }}
    .filter-box {{ flex: 1 1 300px; max-width: 420px; }}
    .filter-box input {{
      width: 100%;
      background: var(--bg-panel);
      border: 1px solid var(--border);
      color: var(--text-main);
      padding: 0.65rem 0.95rem;
      border-radius: 6px;
      font-size: 0.92rem;
    }}
    .filter-box input:focus {{ outline: 2px solid var(--accent); border-color: transparent; }}
    main {{
      max-width: 1260px;
      margin: 0 auto;
      padding: 1.5rem 1.25rem 3rem;
      display: grid;
      gap: 1.5rem;
    }}
    .stats-strip {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 0.9rem;
    }}
    .stat-box {{
      background: var(--bg-panel);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.85rem 1rem;
    }}
    .stat-box .label {{ font-size: 0.78rem; color: var(--text-muted); text-transform: uppercase; }}
    .stat-box .value {{ font-size: 1.15rem; font-weight: 700; color: #fff; margin-top: 0.15rem; }}
    .tables-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
      gap: 1.25rem;
    }}
    .panel {{
      background: var(--bg-panel);
      border: 1px solid var(--border);
      border-radius: 8px;
      overflow: hidden;
    }}
    .panel-header {{
      background: var(--bg-panel-alt);
      padding: 0.8rem 1rem;
      border-bottom: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
      align-items: center;
    }}
    .panel-header h2 {{ font-size: 1rem; color: #fff; }}
    .panel-sub {{ font-size: 0.78rem; color: var(--text-muted); }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
    th, td {{ padding: 0.6rem 0.9rem; text-align: left; border-bottom: 1px solid var(--border); }}
    th {{
      color: var(--text-muted);
      font-size: 0.76rem;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      background: rgba(0, 0, 0, 0.14);
    }}
    td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
    .muted {{ color: var(--text-muted); width: 42px; }}
    tbody tr.game-row {{ cursor: pointer; transition: background 0.12s ease; }}
    tbody tr.game-row:hover, tbody tr.game-row:focus {{ background: var(--bg-hover); outline: none; }}
    tbody tr:last-child td {{ border-bottom: none; }}
    .game-title {{ font-weight: 600; color: var(--accent); display: block; }}
    .appid-tag {{ font-size: 0.74rem; color: var(--text-muted); }}
    .stat-green {{ color: var(--green); font-weight: 600; }}
    .discount-pill {{
      background: var(--discount-bg);
      color: var(--discount-text);
      font-weight: 700;
      font-size: 0.75rem;
      padding: 0.1rem 0.38rem;
      border-radius: 4px;
      margin-right: 0.3rem;
    }}
    .releases-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
      gap: 0.9rem;
      padding: 1rem;
    }}
    .release-card {{
      background: var(--bg-panel-alt);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 0.85rem 0.95rem;
      cursor: pointer;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      gap: 0.5rem;
    }}
    .release-card:hover, .release-card:focus {{ background: var(--bg-hover); border-color: var(--accent); outline: none; }}
    .release-meta {{ font-size: 0.75rem; color: var(--accent); font-weight: 600; text-transform: uppercase; }}
    .release-name {{ font-weight: 600; color: #fff; font-size: 0.94rem; }}
    .release-bottom {{ display: flex; justify-content: space-between; font-size: 0.82rem; color: var(--text-muted); }}
    .modal-backdrop {{
      position: fixed;
      inset: 0;
      background: rgba(9, 13, 18, 0.78);
      display: none;
      align-items: center;
      justify-content: center;
      padding: 1.25rem;
      z-index: 200;
    }}
    .modal-backdrop.open {{ display: flex; }}
    .modal {{
      background: var(--bg-panel);
      border: 1px solid var(--accent);
      border-radius: 10px;
      max-width: 540px;
      width: 100%;
      padding: 1.35rem 1.5rem;
      box-shadow: 0 20px 45px rgba(0, 0, 0, 0.55);
    }}
    .modal-top {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 1rem; margin-bottom: 0.85rem; }}
    .modal-top h3 {{ font-size: 1.2rem; color: #fff; }}
    .close-btn {{
      background: var(--bg-panel-alt);
      border: 1px solid var(--border);
      color: var(--text-main);
      padding: 0.3rem 0.65rem;
      border-radius: 6px;
      cursor: pointer;
      font-weight: 600;
    }}
    .modal-desc {{ font-size: 0.9rem; color: var(--text-muted); margin-bottom: 1rem; }}
    .meta-grid {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 0.65rem;
      background: var(--bg-panel-alt);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 0.85rem;
      font-size: 0.85rem;
    }}
    .meta-grid span {{ color: var(--text-muted); display: block; font-size: 0.75rem; }}
    .meta-grid strong {{ color: #fff; }}
    .hidden-section {{ display: none !important; }}
    footer {{
      border-top: 1px solid var(--border);
      padding: 1.25rem;
      text-align: center;
      font-size: 0.82rem;
      color: var(--text-muted);
    }}
  </style>
</head>
<body>

  <header>
    <div class="header-inner">
      <div class="brand">
        <span>SteamDB Clean Monitor</span>
        <span class="lock-pill">Under-18 &bull; No External Links</span>
      </div>
      <div class="tab-bar" role="tablist" aria-label="Dashboard Views">
        <button type="button" class="tab-btn active" data-view="all">All Panels</button>
        <button type="button" class="tab-btn" data-view="most-played">Most Played</button>
        <button type="button" class="tab-btn" data-view="top-sellers">Top Sellers &amp; Deals</button>
        <button type="button" class="tab-btn" data-view="releases">New Releases</button>
      </div>
    </div>
  </header>

  <section class="hero">
    <div class="hero-inner">
      <div>
        <h1>Sanitized Steam Statistics &amp; Deals</h1>
        <p>18+ &amp; Mature titles stripped &bull; External links disabled &bull; Click any row for on-page details</p>
      </div>
      <div class="filter-box">
        <input type="search" id="localFilter" placeholder="Filter visible games by title or AppID..." autocomplete="off" aria-label="Filter games locally">
      </div>
    </div>
  </section>

  <main>
    <section class="stats-strip" aria-label="Refresh Summary">
      <div class="stat-box">
        <div class="label">Last Cloud Refresh</div>
        <div class="value">{html.escape(payload["updated_utc"])}</div>
      </div>
      <div class="stat-box">
        <div class="label">Store Region</div>
        <div class="value">{html.escape(payload["region"])}</div>
      </div>
      <div class="stat-box">
        <div class="label">Approved Sub-18 Apps</div>
        <div class="value">{payload["approved_count"]} / {payload["inspected_count"]}</div>
      </div>
      <div class="stat-box">
        <div class="label">External Navigation</div>
        <div class="value" style="color: var(--green);">Blocked (CSP)</div>
      </div>
    </section>

    <section class="tables-grid">
      <div class="panel view-section" data-section="most-played">
        <div class="panel-header">
          <h2>Most Played Games</h2>
          <span class="panel-sub">Click row for details</span>
        </div>
        <table>
          <thead>
            <tr>
              <th>Rank</th>
              <th>Game</th>
              <th class="num">Players Now</th>
              <th class="num">24h Peak</th>
            </tr>
          </thead>
          <tbody>
            {build_most_played_rows(payload["most_played"])}
          </tbody>
        </table>
      </div>

      <div class="panel view-section" data-section="top-sellers">
        <div class="panel-header">
          <h2>Global Top Sellers</h2>
          <span class="panel-sub">Under-18 filtered</span>
        </div>
        <table>
          <thead>
            <tr>
              <th>Game</th>
              <th class="num">Players Now</th>
              <th class="num">Price</th>
            </tr>
          </thead>
          <tbody>
            {build_store_rows(payload["top_sellers"], show_discount=True)}
          </tbody>
        </table>
      </div>

      <div class="panel view-section" data-section="top-sellers">
        <div class="panel-header">
          <h2>Active Featured Specials</h2>
          <span class="panel-sub">Discounted titles</span>
        </div>
        <table>
          <thead>
            <tr>
              <th>Game</th>
              <th class="num">Players Now</th>
              <th class="num">Deal Price</th>
            </tr>
          </thead>
          <tbody>
            {build_store_rows(payload["specials"], show_discount=True)}
          </tbody>
        </table>
      </div>
    </section>

    <section class="panel view-section" data-section="releases">
      <div class="panel-header">
        <h2>Filtered New Releases</h2>
        <span class="panel-sub">18+ &amp; Mature titles stripped</span>
      </div>
      <div class="releases-grid">
        {build_release_cards(payload["new_releases"])}
      </div>
    </section>
  </main>

  <div id="detailModal" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="modalTitle">
    <div class="modal">
      <div class="modal-top">
        <div>
          <h3 id="modalTitle">Game Title</h3>
          <div id="modalAppId" class="appid-tag"></div>
        </div>
        <button type="button" class="close-btn" id="closeModalBtn">Close (Esc)</button>
      </div>
      <p id="modalDesc" class="modal-desc"></p>
      <div class="meta-grid">
        <div><span>Players Right Now</span><strong id="modalPlayers">-</strong></div>
        <div><span>Store Price</span><strong id="modalPrice">-</strong></div>
        <div><span>Developer</span><strong id="modalDev">-</strong></div>
        <div><span>Release Date</span><strong id="modalRelease">-</strong></div>
        <div><span>Genres</span><strong id="modalGenres">-</strong></div>
        <div><span>Platforms</span><strong id="modalPlatforms">-</strong></div>
      </div>
    </div>
  </div>

  <footer>
    Self-contained static dashboard. Zero external links, trackers, cookies, login prompts, or 18+ titles.
  </footer>

  <script>
    (function () {{
      window.open = function () {{ return null; }};
      document.addEventListener('click', function (e) {{
        const anchor = e.target.closest('a');
        if (anchor) {{
          e.preventDefault();
          e.stopPropagation();
        }}
      }}, true);

      const DATA = {safe_json};
      const catalog = DATA.catalog || {{}};

      const filterInput = document.getElementById('localFilter');
      const items = document.querySelectorAll('.game-row');
      filterInput.addEventListener('input', function () {{
        const q = filterInput.value.trim().toLowerCase();
        items.forEach(function (el) {{
          const match = !q || el.textContent.toLowerCase().includes(q);
          el.style.display = match ? '' : 'none';
        }});
      }});

      const tabBtns = document.querySelectorAll('.tab-btn');
      const sections = document.querySelectorAll('.view-section');
      tabBtns.forEach(function (btn) {{
        btn.addEventListener('click', function () {{
          const view = btn.getAttribute('data-view');
          tabBtns.forEach(function (b) {{ b.classList.remove('active'); }});
          btn.classList.add('active');
          sections.forEach(function (sec) {{
            if (view === 'all' || sec.getAttribute('data-section') === view) {{
              sec.classList.remove('hidden-section');
            }} else {{
              sec.classList.add('hidden-section');
            }}
          }});
        }});
      }});

      const modal = document.getElementById('detailModal');
      const closeBtn = document.getElementById('closeModalBtn');

      function openInspector(appid) {{
        const info = catalog[String(appid)];
        if (!info) return;
        document.getElementById('modalTitle').textContent = info.name;
        document.getElementById('modalAppId').textContent = 'Steam AppID: ' + info.appid;
        document.getElementById('modalDesc').textContent = info.short_desc || 'No description provided.';
        document.getElementById('modalPlayers').textContent = Number(info.current_players || 0).toLocaleString();
        document.getElementById('modalPrice').textContent = info.discount_pct > 0
          ? info.price + ' (-' + info.discount_pct + '%)'
          : info.price;
        document.getElementById('modalDev').textContent = info.developers || 'Unknown';
        document.getElementById('modalRelease').textContent = info.release_date || 'Unknown';
        document.getElementById('modalGenres').textContent = (info.genres && info.genres.length) ? info.genres.join(', ') : 'General';
        document.getElementById('modalPlatforms').textContent = (info.platforms && info.platforms.length) ? info.platforms.join(', ') : 'Windows';
        modal.classList.add('open');
      }}

      items.forEach(function (el) {{
        el.addEventListener('click', function () {{
          openInspector(el.getAttribute('data-appid'));
        }});
        el.addEventListener('keydown', function (e) {{
          if (e.key === 'Enter' || e.key === ' ') {{
            e.preventDefault();
            openInspector(el.getAttribute('data-appid'));
          }}
        }});
      }});

      closeBtn.addEventListener('click', function () {{ modal.classList.remove('open'); }});
      modal.addEventListener('click', function (e) {{
        if (e.target === modal) modal.classList.remove('open');
      }});
      document.addEventListener('keydown', function (e) {{
        if (e.key === 'Escape') modal.classList.remove('open');
      }});
    }})();
  </script>
</body>
</html>
"""


def write_atomic(output_path: Path, content: str) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(output_path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_name, output_path)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate a sanitized, link-free Steam HTML dashboard.")
    parser.add_argument("--output", default="_site/index.html", help="Output HTML filename")
    parser.add_argument("--cc", default="GB", help="Two-letter country code for regional pricing (default: GB)")
    parser.add_argument("--interval", type=int, default=0, help="Local loop interval in minutes (0 = run once)")
    args = parser.parse_args()

    out_path = Path(args.output).resolve()
    browser_refresh = max(args.interval * 60, 900) if args.interval > 0 else 900

    while True:
        try:
            payload = collect_steam_data(cc=args.cc)
            if payload["approved_count"] == 0:
                print("  Error: Zero apps approved (likely temporary Steam rate-limit); keeping previous live site.", file=sys.stderr)
                if args.interval <= 0:
                    sys.exit(1)
            else:
                html_doc = render_locked_html(payload, browser_refresh_seconds=browser_refresh)
                write_atomic(out_path, html_doc)
                print(
                    f"  Saved {out_path} | Approved: {payload['approved_count']} apps "
                    f"(Filtered out: {payload['filtered_out_count']})"
                )
        except Exception as exc:
            print(f"  Error during refresh: {exc}", file=sys.stderr)
            if args.interval <= 0:
                sys.exit(1)

        if args.interval <= 0:
            break
        time.sleep(args.interval * 60)


if __name__ == "__main__":
    main()

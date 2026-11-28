#!/usr/bin/env python3
"""Generate a dark bento GitHub stats SVG (language radar, top bars, and activity summary)."""

from __future__ import annotations

import base64
import datetime as dt
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape

USERNAME = os.environ.get("GITHUB_USERNAME", "CajesJM")
ACCENT = "#ef4444"  # Signal Orbit crimson accent (use "#2dd4bf" for teal)
OUTPUT_PATH = Path(__file__).resolve().parent.parent / "assets" / "stats.svg"

LANGUAGE_COLORS: dict[str, str] = {
    "TypeScript": "#3b82f6",
    "CSS": "#a855f7",
    "HTML": "#f97316",
    "JavaScript": "#eab308",
    "Python": "#06b6d4",
    "PHP": "#8b5cf6",
    "Blade": "#f43f5e",
    "C#": "#22c55e",
    "Dart": "#38bdf8",
    "Java": "#f59e0b",
    "Go": "#14b8a6",
    "Rust": "#fb923c",
}
FALLBACK_LANG_COLOR = "#94a3b8"


def _http_json(
    url: str,
    token: str | None = None,
    payload: dict | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict | list:
    headers = {
        "User-Agent": "cajesjm-profile-stats-generator",
        "Accept": "application/vnd.github+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if extra_headers:
        headers.update(extra_headers)

    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_via_graphql(username: str, token: str) -> dict:
    """Fetch complete repository, language, commit, PR, and star stats via GitHub GraphQL API."""
    query = """
    query($login: String!) {
      user(login: $login) {
        repositories(ownerAffiliations: OWNER, isFork: false, first: 100) {
          totalCount
          nodes {
            stargazerCount
            languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
              edges {
                size
                node {
                  name
                  color
                }
              }
            }
          }
        }
        contributionsCollection {
          totalCommitContributions
          restrictedContributionsCount
        }
        pullRequests {
          totalCount
        }
      }
    }
    """
    resp = _http_json(
        "https://api.github.com/graphql",
        token=token,
        payload={"query": query, "variables": {"login": username}},
    )
    if "errors" in resp:
        raise RuntimeError(f"GraphQL error: {resp['errors']}")

    user = resp["data"]["user"]
    repos = user["repositories"]
    lang_bytes: dict[str, int] = {}
    stars = 0

    for node in repos.get("nodes", []):
        stars += int(node.get("stargazerCount", 0))
        for edge in node.get("languages", {}).get("edges", []):
            name = edge["node"]["name"]
            lang_bytes[name] = lang_bytes.get(name, 0) + int(edge["size"])

    contrib = user["contributionsCollection"]
    commits = int(contrib.get("totalCommitContributions", 0)) + int(
        contrib.get("restrictedContributionsCount", 0)
    )

    return {
        "languages": lang_bytes,
        "repositories": int(repos.get("totalCount", 0)),
        "commits": commits,
        "pull_requests": int(user["pullRequests"].get("totalCount", 0)),
        "stars": stars,
    }


def fetch_via_rest(username: str, token: str | None = None) -> dict:
    """Fallback public REST API fetcher when no GraphQL token is available locally."""
    user = _http_json(f"https://api.github.com/users/{urllib.parse.quote(username)}", token=token)
    repos = _http_json(
        f"https://api.github.com/users/{urllib.parse.quote(username)}/repos?per_page=100&type=owner",
        token=token,
    )

    lang_bytes: dict[str, int] = {}
    stars = 0
    owned_count = 0

    for repo in repos:
        if repo.get("fork"):
            continue
        owned_count += 1
        stars += int(repo.get("stargazers_count", 0))
        langs_url = repo.get("languages_url")
        if langs_url:
            try:
                repo_langs = _http_json(langs_url, token=token)
                for name, size in repo_langs.items():
                    lang_bytes[name] = lang_bytes.get(name, 0) + int(size)
            except urllib.error.HTTPError:
                pass

    pull_requests = 0
    try:
        pr_q = urllib.parse.quote(f"type:pr author:{username}")
        pr_res = _http_json(f"https://api.github.com/search/issues?q={pr_q}&per_page=1", token=token)
        pull_requests = int(pr_res.get("total_count", 0))
    except Exception:
        pull_requests = 0

    commits = 0
    since_date = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=365)).strftime("%Y-%m-%d")
    try:
        commit_q = urllib.parse.quote(f"author:{username} committer-date:>{since_date}")
        commit_res = _http_json(
            f"https://api.github.com/search/commits?q={commit_q}&per_page=1",
            token=token,
            extra_headers={"Accept": "application/vnd.github.cloak-preview+json"},
        )
        commits = int(commit_res.get("total_count", 0))
    except Exception:
        commits = 0

    if commits == 0:
        try:
            events = _http_json(
                f"https://api.github.com/users/{urllib.parse.quote(username)}/events/public?per_page=100",
                token=token,
            )
            for ev in events:
                if ev.get("type") == "PushEvent":
                    commits += int(ev.get("payload", {}).get("size", 0))
        except Exception:
            pass

    return {
        "languages": lang_bytes,
        "repositories": owned_count or int(user.get("public_repos", 0)),
        "commits": commits,
        "pull_requests": pull_requests,
        "stars": stars,
    }


def format_pct(pct: float) -> str:
    if pct >= 10:
        return f"{round(pct)}%"
    return f"{pct:.1f}%"


def fetch_embedded_fonts_css(display_text: str, mono_text: str) -> str:
    """Fetch subsetted Space Grotesk and JetBrains Mono woff2 fonts and return an inline <style> block."""
    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    queries = [
        ("Space Grotesk", "Space+Grotesk:wght@700", display_text),
        ("JetBrains Mono", "JetBrains+Mono:wght@500;600;700", mono_text),
    ]
    rules: list[str] = []
    try:
        for family_name, family_param, text in queries:
            unique_text = "".join(sorted(set(text)))
            css_url = (
                f"https://fonts.googleapis.com/css2?family={family_param}"
                f"&text={urllib.parse.quote(unique_text)}&display=swap"
            )
            req = urllib.request.Request(css_url, headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=15) as resp:
                css = resp.read().decode("utf-8")
            for blk in re.findall(r"@font-face\s*\{([^}]+)\}", css):
                m_w = re.search(r"font-weight:\s*(\d+);", blk)
                m_u = re.search(r"url\((https://[^)]+)\)", blk)
                if not m_w or not m_u:
                    continue
                weight = m_w.group(1)
                font_req = urllib.request.Request(m_u.group(1), headers={"User-Agent": ua})
                with urllib.request.urlopen(font_req, timeout=15) as font_resp:
                    b64 = base64.b64encode(font_resp.read()).decode("ascii")
                rules.append(
                    "      @font-face {\n"
                    f"        font-family: '{family_name}';\n"
                    "        font-style: normal;\n"
                    f"        font-weight: {weight};\n"
                    f"        src: url('data:font/woff2;base64,{b64}') format('woff2');\n"
                    "      }"
                )
    except Exception:
        return ""

    if not rules:
        return ""
    return '<style type="text/css">\n' + "\n".join(rules) + "\n    </style>"


def _corner_ticks(x: float, y: float, w: float, h: float, inset: float = 7.0, arm: float = 6.0) -> str:
    """Render subtle 6px crimson corner L-ticks inside a rounded card."""
    x1, y1 = x + inset, y + inset
    x2, y2 = x + w - inset, y + h - inset
    paths = [
        f"M {x1:.1f} {y1 + arm:.1f} V {y1:.1f} H {x1 + arm:.1f}",
        f"M {x2 - arm:.1f} {y1:.1f} H {x2:.1f} V {y1 + arm:.1f}",
        f"M {x1:.1f} {y2 - arm:.1f} V {y2:.1f} H {x1 + arm:.1f}",
        f"M {x2 - arm:.1f} {y2:.1f} H {x2:.1f} V {y2 - arm:.1f}",
    ]
    return (
        f'<path d="{" ".join(paths)}" fill="none" stroke="{ACCENT}" '
        f'stroke-opacity="0.55" stroke-width="1.2" stroke-linecap="round" />'
    )


def render_svg(stats: dict) -> str:
    lang_bytes: dict[str, int] = stats.get("languages", {})
    sorted_langs = sorted(lang_bytes.items(), key=lambda kv: kv[1], reverse=True)[:4]
    total_top_bytes = sum(size for _, size in sorted_langs) or 1

    top_langs = [
        {
            "name": name,
            "bytes": size,
            "pct": (size / total_top_bytes) * 100.0,
            "color": LANGUAGE_COLORS.get(name, FALLBACK_LANG_COLOR),
        }
        for name, size in sorted_langs
    ]

    while len(top_langs) < 4:
        top_langs.append({"name": "Other", "bytes": 0, "pct": 0.0, "color": FALLBACK_LANG_COLOR})

    # Radar geometry (top-left card: x=6..432, y=6..302 -> center=(219, 158))
    cx, cy = 219.0, 158.0
    max_r = 72.0
    max_pct = max((item["pct"] for item in top_langs), default=1.0) or 1.0

    # Axis directions: Top, Right, Bottom, Left
    axes = [
        (0.0, -1.0, "middle", 0.0, -12.0),
        (1.0, 0.0, "start", 12.0, 4.0),
        (0.0, 1.0, "middle", 0.0, 18.0),
        (-1.0, 0.0, "end", -12.0, 4.0),
    ]

    ring_polygons = []
    for scale in (0.25, 0.50, 0.75, 1.00):
        r = max_r * scale
        pts = " ".join(f"{cx + dx * r:.1f},{cy + dy * r:.1f}" for dx, dy, *_ in axes)
        ring_polygons.append(
            f'<polygon points="{pts}" fill="none" stroke="#27272a" stroke-width="1" />'
        )

    data_points = []
    vertex_halos = []
    vertex_dots = []
    axis_labels = []
    mono_font = "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
    display_font = "'Space Grotesk', system-ui, -apple-system, 'Segoe UI', sans-serif"

    for idx, (item, (dx, dy, anchor, lx_off, ly_off)) in enumerate(zip(top_langs, axes)):
        ratio = math.sqrt(max(item["pct"], 0.0) / max_pct) if max_pct > 0 else 0.0
        r = max_r * max(ratio, 0.06 if item["pct"] > 0 else 0.0)
        px = cx + dx * r
        py = cy + dy * r
        data_points.append(f"{px:.1f},{py:.1f}")
        begin_off = f"{-0.7 * idx:.1f}s"
        vertex_halos.append(
            f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3.5" fill="none" stroke="{ACCENT}" stroke-width="1.2" opacity="0.65">'
            f'<animate attributeName="r" values="3.5;8" dur="2.8s" begin="{begin_off}" repeatCount="indefinite" />'
            f'<animate attributeName="opacity" values="0.65;0" dur="2.8s" begin="{begin_off}" repeatCount="indefinite" />'
            f"</circle>"
        )
        vertex_dots.append(
            f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3.5" fill="{ACCENT}" stroke="#09090b" stroke-width="1.2" />'
        )
        lx = cx + dx * max_r + lx_off
        ly = cy + dy * max_r + ly_off
        axis_labels.append(
            f'<text x="{lx:.1f}" y="{ly:.1f}" fill="#e4e4e7" font-family="{mono_font}" '
            f'font-size="11.5" font-weight="500" text-anchor="{anchor}">{escape(item["name"])}</text>'
        )

    # Top languages stacked bar & rows (top-right card: x=448..874, y=6..302)
    bar_x = 468.0
    bar_w = 386.0
    stacked_segments = []
    cursor_x = bar_x
    for idx, item in enumerate(top_langs):
        seg_w = (bar_w * item["pct"] / 100.0) if idx < len(top_langs) - 1 else max(0.0, bar_x + bar_w - cursor_x)
        if seg_w > 0:
            stacked_segments.append(
                f'<rect x="{cursor_x:.2f}" y="52" width="{seg_w:.2f}" height="7" fill="{item["color"]}" />'
            )
        cursor_x += seg_w

    lang_rows = []
    row_start_y = 92.0
    row_step = 45.0
    pct_strings = []
    for idx, item in enumerate(top_langs):
        ry = row_start_y + idx * row_step
        fill_w = max(4.0 if item["pct"] > 0 else 0.0, bar_w * (item["pct"] / 100.0))
        pct_str = format_pct(item["pct"])
        pct_strings.append(pct_str)
        lang_rows.append(
            f'''<g>
      <circle cx="{bar_x + 5:.1f}" cy="{ry - 4:.1f}" r="4.5" fill="{item["color"]}" />
      <text x="{bar_x + 17:.1f}" y="{ry:.1f}" fill="#f4f4f5" font-family="{mono_font}" font-size="13" font-weight="500">{escape(item["name"])}</text>
      <text x="{bar_x + bar_w:.1f}" y="{ry:.1f}" fill="{ACCENT}" font-family="{mono_font}" font-size="13" font-weight="600" text-anchor="end">{pct_str}</text>
      <rect x="{bar_x:.1f}" y="{ry + 10:.1f}" width="{bar_w:.1f}" height="5" rx="2.5" fill="#27272a" />
      <rect x="{bar_x:.1f}" y="{ry + 10:.1f}" width="{fill_w:.2f}" height="5" rx="2.5" fill="{item["color"]}" />
    </g>'''
        )

    today_str = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    metrics = [
        ("Repositories", str(stats.get("repositories", 0))),
        ("Commits in the last year", str(stats.get("commits", 0))),
        ("Pull requests", str(stats.get("pull_requests", 0))),
        ("Stars earned", str(stats.get("stars", 0))),
    ]

    metric_cells = []
    col_w = 868.0 / 4.0
    for idx, (label, val) in enumerate(metrics):
        cell_x = 6.0 + idx * col_w
        if idx > 0:
            metric_cells.append(
                f'<line x1="{cell_x:.1f}" y1="330" x2="{cell_x:.1f}" y2="398" stroke="#27272a" stroke-width="1" />'
            )
        metric_cells.append(
            f'''<g>
      <rect x="{cell_x + 22:.1f}" y="330" width="22" height="2.5" rx="1.25" fill="{ACCENT}" fill-opacity="0.8" />
      <text x="{cell_x + 22:.1f}" y="352" fill="#a1a1aa" font-family="{mono_font}" font-size="11.5" font-weight="500">{escape(label)}</text>
      <text x="{cell_x + 22:.1f}" y="390" fill="{ACCENT}" font-family="{mono_font}" font-size="28" font-weight="700">{escape(val)}</text>
    </g>'''
        )

    display_chars = "Language radar Top languages"
    mono_chars = (
        "Code proportion by language, square-root scale updated on "
        + today_str
        + " ".join(item["name"] for item in top_langs)
        + " ".join(pct_strings)
        + " ".join(f"{label} {val}" for label, val in metrics)
    )
    font_style_block = fetch_embedded_fonts_css(display_chars, mono_chars)
    style_section = f"\n    {font_style_block}" if font_style_block else ""

    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 880 420" width="880" height="420" role="img" aria-label="GitHub language stats and activity for {escape(USERNAME)}">
  <defs>{style_section}
    <clipPath id="stacked-bar-clip">
      <rect x="{bar_x:.1f}" y="52" width="{bar_w:.1f}" height="7" rx="3.5" />
    </clipPath>
    <linearGradient id="card-bg" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#121215" />
      <stop offset="100%" stop-color="#09090b" />
    </linearGradient>
    <radialGradient id="radar-glow" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="{ACCENT}" stop-opacity="0.18" />
      <stop offset="100%" stop-color="{ACCENT}" stop-opacity="0" />
    </radialGradient>
    <linearGradient id="bar-shimmer" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#ffffff" stop-opacity="0" />
      <stop offset="50%" stop-color="#ffffff" stop-opacity="0.26" />
      <stop offset="100%" stop-color="#ffffff" stop-opacity="0" />
    </linearGradient>
  </defs>

  <!-- Outer Canvas -->
  <rect x="0" y="0" width="880" height="420" fill="none" />

  <!-- Top-Left Card: Language Radar -->
  <rect x="6" y="6" width="426" height="296" rx="10" fill="url(#card-bg)" stroke="#d4d4d8" stroke-width="1.2" />
  {_corner_ticks(6, 6, 426, 296)}
  <circle cx="26" cy="29" r="3.2" fill="none" stroke="{ACCENT}" stroke-width="1.2" opacity="0.65">
    <animate attributeName="r" values="3.2;8" dur="2.4s" repeatCount="indefinite" />
    <animate attributeName="opacity" values="0.65;0" dur="2.4s" repeatCount="indefinite" />
  </circle>
  <circle cx="26" cy="29" r="3.2" fill="{ACCENT}" />
  <text x="38" y="34" fill="{ACCENT}" font-family="{display_font}" font-size="15.5" font-weight="700">Language radar</text>

  <!-- Breathing Radar Glow & Sonar Ripple -->
  <circle cx="{cx:.1f}" cy="{cy:.1f}" r="84" fill="url(#radar-glow)">
    <animate attributeName="opacity" values="0.65;1;0.65" dur="5s" repeatCount="indefinite" />
  </circle>
  <circle cx="{cx:.1f}" cy="{cy:.1f}" r="18" fill="none" stroke="{ACCENT}" stroke-width="1" stroke-opacity="0.32">
    <animate attributeName="r" values="18;78" dur="4.6s" repeatCount="indefinite" />
    <animate attributeName="stroke-opacity" values="0.32;0" dur="4.6s" repeatCount="indefinite" />
  </circle>

  <!-- Radar Grid -->
  {"".join(ring_polygons)}
  <line x1="{cx:.1f}" y1="{cy - max_r:.1f}" x2="{cx:.1f}" y2="{cy + max_r:.1f}" stroke="#27272a" stroke-width="1" />
  <line x1="{cx - max_r:.1f}" y1="{cy:.1f}" x2="{cx + max_r:.1f}" y2="{cy:.1f}" stroke="#27272a" stroke-width="1" />

  <!-- Radar Data Polygon -->
  <polygon points="{" ".join(data_points)}" fill="{ACCENT}" fill-opacity="0.22" stroke="{ACCENT}" stroke-width="2" stroke-linejoin="round">
    <animate attributeName="fill-opacity" values="0.22;0.34;0.22" dur="4.2s" repeatCount="indefinite" />
  </polygon>
  {"".join(vertex_halos)}
  {"".join(vertex_dots)}
  {"".join(axis_labels)}

  <text x="26" y="286" fill="#71717a" font-family="{mono_font}" font-size="10.5" font-weight="500">Code proportion by language, square-root scale</text>

  <!-- Top-Right Card: Top Languages -->
  <rect x="448" y="6" width="426" height="296" rx="10" fill="url(#card-bg)" stroke="#d4d4d8" stroke-width="1.2" />
  {_corner_ticks(448, 6, 426, 296)}
  <circle cx="468" cy="29" r="3.2" fill="none" stroke="{ACCENT}" stroke-width="1.2" opacity="0.65">
    <animate attributeName="r" values="3.2;8" dur="2.4s" begin="-1.2s" repeatCount="indefinite" />
    <animate attributeName="opacity" values="0.65;0" dur="2.4s" begin="-1.2s" repeatCount="indefinite" />
  </circle>
  <circle cx="468" cy="29" r="3.2" fill="{ACCENT}" />
  <text x="480" y="34" fill="{ACCENT}" font-family="{display_font}" font-size="15.5" font-weight="700">Top languages</text>

  <g clip-path="url(#stacked-bar-clip)">
    <rect x="{bar_x:.1f}" y="52" width="{bar_w:.1f}" height="7" fill="#27272a" />
    {"".join(stacked_segments)}
    <rect x="408" y="52" width="60" height="7" fill="url(#bar-shimmer)">
      <animate attributeName="x" from="408" to="860" dur="5.5s" repeatCount="indefinite" />
    </rect>
  </g>

  {"".join(lang_rows)}

  <text x="468" y="286" fill="#71717a" font-family="{mono_font}" font-size="10.5" font-weight="500">updated on {today_str}</text>

  <!-- Bottom Card: Activity Summary -->
  <rect x="6" y="316" width="868" height="96" rx="10" fill="url(#card-bg)" stroke="#d4d4d8" stroke-width="1.2" />
  {_corner_ticks(6, 316, 868, 96)}
  {"".join(metric_cells)}
</svg>
'''


def main() -> None:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        try:
            stats = fetch_via_graphql(USERNAME, token)
        except Exception as exc:
            print(f"GraphQL fetch failed ({exc}); falling back to REST API.")
            stats = fetch_via_rest(USERNAME, token=token)
    else:
        stats = fetch_via_rest(USERNAME)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    svg = render_svg(stats)
    OUTPUT_PATH.write_text(svg, encoding="utf-8")
    print(f"Generated {OUTPUT_PATH} for {USERNAME}: {stats}")


if __name__ == "__main__":
    main()

<div align="center">

<img src="web/public/icon.png" width="88" height="88" alt="AniSignal logo">

# AniSignal

**Let what matters find you.**

A self-hosted, cross-platform event radar and signal desk.<br>
It gathers scattered public updates across official accounts, notice boards, videos, open-source repositories, web pages, and RSS feeds, consolidates them into source-backed events and periodic reports, and delivers what you care about to the web, email, Webhooks, RSS, QQ, and AI clients.

<p>
<a href="https://github.com/tianyin231/AniSignal/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/tianyin231/AniSignal/ci.yml?branch=main&style=flat-square&logo=githubactions&logoColor=white&label=CI"></a>
<a href="https://github.com/tianyin231/AniSignal/actions/workflows/docker-publish.yml"><img alt="Docker Image" src="https://img.shields.io/github/actions/workflow/status/tianyin231/AniSignal/docker-publish.yml?branch=main&style=flat-square&logo=docker&logoColor=white&label=GHCR%20amd64%20%7C%20arm64"></a>
<a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/License-AGPL--3.0-blue?style=flat-square"></a>
<img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white">
<img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white">
<img alt="Nuxt 4" src="https://img.shields.io/badge/Nuxt-4-00DC82?style=flat-square&logo=nuxt&logoColor=white">
</p>

**[Live Demo](https://anisignal.xyz/)** · [Interactive Tour](https://anisignal.xyz/intro) · [Quick Start](#quick-start) · [Deployment](docs/deployment.md) · [Features](docs/features.md) · [Changelog](https://anisignal.xyz/project) · [Issues](https://github.com/tianyin231/AniSignal/issues)

[简体中文](README.md) · **English**

</div>

<a href="https://anisignal.xyz/">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/home-dark.webp">
    <img src="docs/assets/readme/home-light.webp" alt="AniSignal home page: today's signals, upcoming and ongoing events" width="100%">
  </picture>
</a>

---

Keeping up with a game's next patch, a pre-ordered figure's real shipping status, or fast-moving AI releases usually means bouncing between Bilibili, YouTube, official notice boards, community threads, and a dozen RSS feeds—where identical news gets reposted ten times while critical schedule changes and early buyer reports sink out of sight.

**AniSignal replaces unread-count fatigue with a structured signal desk:** scattered posts about the same development are consolidated into a single traceable event; multi-month merchandise pre-orders are tracked from announcement to real buyer unboxings; and industry news runs through an independent editorial pipeline with deduplication, heat decay, and daily editions—always keeping a one-click path back to the primary source.

> **Language note:** The web UI and built-in game presets default to Simplified Chinese, while custom sections, RSS/Atom feeds, web pages, GitHub repositories, YouTube channels, and X sources work with content in any language.

## Core Experience

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/assets/readme/event.webp" alt="Event page: key facts, current conclusion and evidence chain">
      <p><b>Event Consolidation &amp; Provenance</b><br>When official posts, patch notes, trailers, and community discussions point to the same story, AniSignal merges them into one event—preserving first-seen timestamps, revision history, and source links while separating confirmed statements from rumors.</p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/assets/readme/products.webp" alt="Merchandise page: product cards with tracking status, price and unboxing count">
      <p><b>End-to-End Merch Fulfillment</b><br>Detects newly announced merchandise, then tracks final-payment windows, shipping notices, real unboxings, and quality feedback over months—distinguishing verified buyer units from sponsored review samples and closing tracking automatically once delivery settles.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/assets/readme/calendar.webp" alt="Event calendar: start, end and maintenance times grouped by game">
      <p><b>Structured Event Calendar</b><br>Extracts banner windows, limited-time events, maintenance schedules, and livestreams directly from announcements into monthly calendar and countdown views, filterable by section with one-click calendar export.</p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/assets/readme/mobile.webp" alt="Mobile layout: home, merchandise detail and calendar">
      <p><b>Crafted for Mobile Screens</b><br>Bottom navigation, touch-first targets, and adaptive light / dark themes are laid out specifically for phones—so links opened from morning emails or chat briefs read effortlessly.</p>
    </td>
  </tr>
</table>

## Built for Self-Hosting

- **Clean Empty-DB Start & Custom Sections**: Fresh deployments boot with zero demo clutter. Create **custom sections** for any game, anime, open-source project, or beat right from `/admin/targets`—or import any of the 15 built-in preset source packs in one click, with bulk enable, disable, and cleanup controls.
- **Progressive Dependencies (No LLM or SMTP Required)**: AI and email are *optional enhancements*, never hard boot requirements. Without an LLM key, rule-based event merging, web-page change diffs, multi-platform ingestion, and deterministic periodic reports run normally, and `/ai` offers a one-click raw-feed view; without SMTP, admins can copy pending registration codes, activate users, or reset passwords directly in `/admin/users`.
- **Zero-SSH Web Administration**: Bilibili login is optional (keyword search and uploader videos work anonymously; login improves dynamics success rate) and can be done in `/admin/targets` via QR scan, password, SMS code, or cookie paste; manage OpenAI-compatible key pools, per-platform HTTP/SOCKS collector proxies, and site compliance links live in the browser. Every source tracks health diagnostics, separate check vs. change timestamps, and automatic exponential backoff, while bot notifications include delivery detail inspection, manual confirmation, and guarded retries.
- **Three-Tier Following & Multi-Channel Delivery**: Beyond public section sources curated by admins, users can subscribe to **title keywords** or run isolated **custom monitors** (Bilibili keyword / uploader, RSS / Atom, custom web-page watch with keyword appears/disappears alerts & match preview / list watch, GitHub releases, YouTube channel, Steam app, or Xiaoheihe; public or private; 3 per user by default). Updates deliver via 08:00 (UTC+8) morning digests, 08:30 (UTC+8) **periodic reports** (daily / weekly), **7 Webhook providers** (Feishu, DingTalk, WeCom, Discord, Bark, ntfy, generic JSON—including official revision Diff alerts), **personal filtered RSS**, **QQ group / DM bots**, and a **read-only MCP Server**.

## Source Adapters & Built-In Presets

Native collectors cover **Bilibili** (official dynamics, user videos, keyword search), **YouTube** (keyless channel RSS by default, optional Data API v3), **Miyoushe**, **official game notice boards**, **standard RSS / Atom**, **custom web page monitoring** (`web_page` single-page diff with keyword appearance/disappearance alerts and list-change detection, optional CSS / XPath selectors, and live parser preview), **GitHub** (repository releases and daily / weekly / monthly Trending editions with AI Chinese briefs), **Steam** (store notices, review snapshots, and live player telemetry), **Xiaoheihe**, and **public X (Twitter) accounts**.

14 game section packs plus an AI News pack (15 preset packs total) ship ready for optional one-click import, alongside a built-in **Xiaoheihe** topic feed section and unlimited custom sections:

| Category | Sections | Preset Sources & Capabilities |
| :--- | :--- | :--- |
| **Full Game Packs** | Wuthering Waves · Genshin Impact · Arknights: Endfield | Official Bilibili (incl. merch / Miyoushe), official site notices, Steam store & telemetry, YouTube channels, community video search |
| **Multi-Source Packs** | Honkai: Star Rail · Arknights · Azur Lane · Goddess of Victory: NIKKE | Official Bilibili / site notices, YouTube channels, community video search |
| **Lightweight Packs** | Zenless Zone Zero · Infinity Nikki · Petit Planet · Honkai: Nexus Anima · Roco Kingdom: World · Azur Promilia · Neverness to Everness | Official Bilibili posts & videos, Steam store, curated community search |
| **Editorial Newsroom** | AI News (`/ai`) | First-party RSS (OpenAI, Anthropic, Google AI, DeepMind, Hugging Face, etc.), Bilibili search & optional X accounts; 48h entity heat decay, dual-pass scoring & 08:00 daily editions |
| **Topic Feeds** | Xiaoheihe (built-in) · Open-Source Trends / Custom Beats | Non-game continuous tracking feeds with GitHub Trending edition archiving, AI structured briefs, Xiaoheihe, and arbitrary web / RSS aggregation |
| **Custom Sections** | Unlimited admin-defined sections (slug, title, palette & aliases) | Any combination of supported platforms (Bilibili, YouTube, RSS/Atom, web pages, GitHub, Steam, Miyoushe, Xiaoheihe, or X), with per-target `Official` badges and periodic report subscriptions |

## Architecture

```mermaid
flowchart LR
    S["Public Sources · Bilibili / Notices / YouTube / X / RSS / Web / GitHub / Steam / Xiaoheihe"] --> C["Scheduler & Workers · collector (arq)"]
    C --> DB[("Storage · MySQL 8.4 + Redis 7")]
    DB --> E["Event Engine · Provenance / Diffs / Calendar"]
    DB --> P["Merch Tracker · Unboxings & Quality"]
    DB --> N["News & Reports · AI News / Briefs / Periodic Reports"]
    E --> API["Async API · api (FastAPI)"]
    P --> API
    N --> API
    API --> W["Web Signal Desk · web (Nuxt 4 SSR)"]
    API --> M["Email Digests · 7 Webhooks · Personal RSS"]
    API --> B["AstrBot / DSH / MaiBot Plugins · QQ Groups & DMs"]
    API --> MCP["Read-Only MCP Server · AI Clients"]
```

Production runs a clean **5-container topology** (`mysql`, `redis`, `api`, `web`, `collector`): `api`, `web`, and `collector` share a single multi-arch image without duplicating disk layers while isolating logs and scaling (`collector` uses Redis-backed leader election and per-target locks for safe horizontal scaling). For local development, the entire backend drops down to **SQLite + an in-process queue** with zero container dependencies.

## Quick Start

### Option 1: Docker Compose (Recommended)

Requires Git, Docker 24+, Docker Compose v2, and **≥ 2 GB RAM**. Official pre-built images at `ghcr.io/tianyin231/anisignal` support both `linux/amd64` and `linux/arm64` out of the box—no on-server builds needed.

**1. Configure `.env`**

```bash
git clone https://github.com/tianyin231/AniSignal.git
cd AniSignal
install -m 600 .env.example .env
```

Edit the core settings in `.env`:

| Variable | Required | Description |
| :--- | :---: | :--- |
| `MYSQL_ROOT_PASSWORD` | Yes | Strong random MySQL password (e.g. `openssl rand -hex 24`) |
| `REDIS_PASSWORD` | Yes | Strong random Redis password (e.g. `openssl rand -hex 24`) |
| `ANISIGNAL_ADMIN_TOKEN` | Yes | Initial bootstrap token for `/admin` (replace `change-me` with a random secret) |
| `ANISIGNAL_PUBLIC_BASE_URL` | Recommended | External site URL (`http://127.0.0.1:8090` locally, or `https://signal.example.com` in production) |
| `WEB_PORT` | No | Host bind address (`127.0.0.1:8090` behind a reverse proxy, or `0.0.0.0:8090` for direct LAN access) |

**2. Pull & launch the stack**

```bash
docker compose pull
docker compose up -d
docker compose ps
```

> Upgrading later: `git pull && docker compose pull && docker compose up -d --remove-orphans` (or pin a release tag via `ANISIGNAL_IMAGE=ghcr.io/tianyin231/anisignal:1.4.0` in `.env`).

**3. Complete 3-step onboarding in the browser**

Open **`http://127.0.0.1:8090/admin`** and enter `ANISIGNAL_ADMIN_TOKEN` (you can bind your personal site account as an admin on first login so future visits enter `/admin` directly from the avatar menu):

1. **Sections & Sources (`/admin/targets`)**: On a fresh install only the AI section is enabled; other built-in sections stay hidden until you import their preset pack or enable them. Create custom sections, import preset packs in one click, and optionally scan a QR code for Bilibili login.
2. **AI Models (optional, `/admin/ai`)**: Connect any OpenAI-compatible endpoint to unlock summaries, calendar extraction, merch discovery, and curated AI News.
3. **Email & Branding (optional, `/admin/settings` & `/admin/users`)**: Configure SMTP for digests and password resets, or manage verification codes directly in `/admin/users`.

> **Environment tips:** Wrap `.env` passwords containing `$` or `#` in single quotes `'...'` so Compose does not interpolate or truncate them. If your host uses a Clash / mihomo TUN `fake-ip` proxy, set `ANISIGNAL_EGRESS_ALLOW_CIDRS=198.18.0.0/15` in `.env`. See the [Deployment & Operations Guide](docs/deployment.md) for Nginx HTTPS templates, SELinux/macOS volume notes, and backups.

### Option 2: Local Development (No Docker / MySQL / Redis)

Requires **Python 3.12+ (`uv`)** and **Node.js 22 (`npm`)**:

```bash
# Terminal 1: Backend (SQLite ./server/local.db + in-process queue, default admin token: local-dev)
cd server
uv run python -m app.local

# Terminal 2: Frontend dev server (http://localhost:3000)
cd web
npm ci
npm run dev
```

## QQ Bot Integration (AstrBot, DeepSeek Harness & MaiBot)

Companion plugins live under [`integrations/`](integrations) and share the same AniSignal companion protocol across official QQ bots and OneBot v11 (NapCat / SnowLuma):

- **AstrBot** ([`AstrBot_Plugin_AniSignal`](https://github.com/tianyin231/AstrBot_Plugin_AniSignal), source in [`integrations/astrbot_plugin_anisignal`](integrations/astrbot_plugin_anisignal)): install via **Plugin Management → Install from Link** (`https://github.com/tianyin231/AstrBot_Plugin_AniSignal`), configure your AniSignal URL and user token, then send `/情报订阅` or `/帮助`. See the [AstrBot plugin README](integrations/astrbot_plugin_anisignal/README.md).
- **DeepSeek Harness (`dsh`)** ([`DSH_Plugin_AniSignal`](https://github.com/tianyin231/DSH_Plugin_AniSignal), source in [`integrations/dsh_plugin_anisignal`](integrations/dsh_plugin_anisignal)): compatible with `@tencent-connect/dsh-qqbot`, `dsh-onebot-qq`, and `dsh-qq-onebot`, with native DSH Settings UI, LLM tools, and lightweight SVG/PNG brief cards. See the [DSH plugin README](integrations/dsh_plugin_anisignal/README.md).
- **MaiBot (1.4.4+ / `maibot-plugin-sdk 2.20+`)** supports a native WebUI settings page, QQ group and DM discovery, PNG briefs, and per-session Maisaka tools. Issue a dedicated Bot Token for each MaiBot instance. [Plugin releases](https://github.com/tianyin231/MaiBot_Plugin_AniSignal/releases/latest) · [MaiBot plugin README](integrations/maibot_plugin_anisignal/README.md)

## AI Client Integration (Built-in Read-Only MCP Server)

AniSignal ships with a stateless, read-only **Streamable HTTP** MCP Server (`/mcp` and `/api/mcp`) ready for Claude Code, Cursor, Windsurf, Antigravity, Cherry Studio, and other MCP clients:

- **Anonymous Public Access**: Point your client to `https://anisignal.xyz/mcp` (or your self-hosted `/mcp`) to query cross-language search, event calendars, active redemption codes, official notice revision diffs, consolidated events, merch fulfillment status, live Steam telemetry, and curated AI News editions.
- **Personalized Access**: Copy a token-authenticated config from **Account → Notifications → AI Assistant** (supports `Authorization: Bearer <token>`, `X-API-Key`, or `?token=`) to respect your section preferences and mute rules and unlock your personal watch feed via `get_my_watch_feed`.

```bash
# Claude Code quick setup (public read-only)
claude mcp add --transport http anisignal https://anisignal.xyz/mcp
```

## Documentation

| Guide | Topics |
| :--- | :--- |
| [Deployment & Operations](docs/deployment.md) | 5-container topology, Nginx HTTPS template, proxy pools & fake-ip, backups, and recovery |
| [Features & Architecture](docs/features.md) | Following tiers, source adapters, event merging, AI News, periodic reports, Webhooks, bots, and MCP |
| [Backend Reference](server/README.md) | FastAPI layout, Alembic migrations, collector adapter interfaces, and test suite |
| [Frontend Reference](web/README.md) | Nuxt 4 SSR layout, Signal Desk design tokens, and component conventions |
| [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) | Local workflow, privacy & SSRF guardrails, and private vulnerability reporting |

## License

Copyright © 2026 tianyin231 and contributors. Released under the [GNU AGPL-3.0](LICENSE): you are free to use, modify, and redistribute this software; if you run a modified version as a network service for others, you must make its complete source code available under AGPL-3.0 (configurable via `source_url` and `contact_email` in `/admin/settings`).

## Acknowledgements

AniSignal was built through iterative pair-programming between a human developer and large language models.

<details>
<summary>Participating models and developer tools</summary>

| Organization | Models |
| :--- | :--- |
| **Anthropic** | `Claude Opus 5.5` |
| **OpenAI** | `GPT-6.2 Sol` · `GPT-6.1 Sol` · `GPT-6 Astra` · `GPT-5.6 Sol` |
| **Google DeepMind** | `Gemini 4 Hydrogen` · `Gemini 4 Neon` · `Gemini 4 Carbon` · `Gemini 3.8 Flash` |
| **xAI** | `Grok 4.7` |
| **StepFun** | `Step 5 Preview` |
| **Zhipu AI** | `GLM-5.3` · `GLM-5.3 Flash` |
| **Xiaomi** | `MiMo v2.6 Pro` |
| **Agnes AI** | `agnes-3.0-flash` · `agnes-2.0-flash` |

Developer tools and agent hosts: `Codex` · `Claude Code` · `ZCode` · `Google Antigravity` · `Ponytail` · `GrokBot` · `Muse` · `GPTDots`

</details>

<div align="center">

<a href="https://github.com/tianyin231/AniSignal/graphs/contributors"><img src="https://contrib.rocks/image?repo=tianyin231/AniSignal" alt="Contributors"></a>

<a href="https://star-history.com/#tianyin231/AniSignal&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=tianyin231/AniSignal&type=Date&theme=dark">
    <img alt="Star History" src="https://api.star-history.com/svg?repos=tianyin231/AniSignal&type=Date" width="600">
  </picture>
</a>

</div>

## Random Wallpaper Credits

The optional random backgrounds automatically fail over across multiple public HTTPS 302 wallpaper APIs and fall back seamlessly to built-in day/night SVG landscapes (with per-session persistence, one-click swap, and safe streaming download):

- **Alcy Random Wallpaper API** (`t.alcy.cc`)
- **MTYQX Random Anime API** (`api.mtyqx.cn`)
- **[Yeqing Blog's random anime image API](https://www.yeqing.net/blog/acg-api/)** (Go implementation open-sourced under MIT at [Yeqingky/acg-api](https://github.com/Yeqingky/acg-api))

Thanks to all upstream maintainers for sharing these services. Third-party APIs aggregate images from the internet and may include AI-generated artwork; copyrights belong to their respective creators (see [Yeqing's copyright statement](https://www.yeqing.net/blog/acg-api/#版权声明)). Self-hosters can configure custom sources via `ANISIGNAL_WALLPAPER_URLS` (and optional `ANISIGNAL_WALLPAPER_MOBILE_URLS`), or set it to `local` to use only the built-in SVG landscapes.

## Bilibili Collector Dependency (bili CLI)

Public Bilibili collection (keyword search, uploader videos, and user dynamics) relies on the open-source CLI [`tamnd/bilibili-cli`](https://github.com/tamnd/bilibili-cli) (`bili` CLI, `v0.3.0`). Thanks to [tamnd](https://github.com/tamnd) (Duc-Tam Nguyen) for maintaining and sharing it. The tool is written in Go and released under the [Apache-2.0](https://github.com/tamnd/bilibili-cli/blob/main/LICENSE) license:

- **Docker deployments**: The official AniSignal image bundles `ghcr.io/tamnd/bili:0.3.0` at build time, so no separate installation is needed.
- **Local source development**: To test Bilibili collection without Docker, download a matching binary from [tamnd/bilibili-cli Releases](https://github.com/tamnd/bilibili-cli/releases) into your `PATH` (or set `ANISIGNAL_BILI_BIN`).

`bili` is an independent client unaffiliated with Bilibili; please access public data responsibly within Bilibili's terms of service.

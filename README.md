# Selectarr

A manual media management tool that integrates **Jellyfin** and/or **Plex** with **Radarr**, **Sonarr**, and **Lidarr**, and optionally **Seerr**. Browse your library as a poster wall, see at a glance who has watched what, and selectively delete media at any level of granularity — with a mandatory confirmation step and optional dry-run mode.

![Movies as a poster grid: per-user watch badges, size on each poster, three movies selected and a selection bar showing 26.8 GB](docs/screenshots/movies-grid.jpg)

| Series page | Confirm before delete | On a phone |
|---|---|---|
| ![Series page with fanart header, season tabs and episode stills, two episodes selected](docs/screenshots/series-detail.jpg) | ![Dry-run confirmation drawer listing three movies with posters and the space that would be freed](docs/screenshots/confirm-drawer.jpg) | ![Movies poster grid on a phone with bottom navigation](docs/screenshots/phone-movies.jpg) |

## Features

- **Poster view** — movies, series and artists as a poster grid with the size on each card; switch to a compact list with one click
- **Per-user watch badges** — one initial per Jellyfin or Plex user on every poster: watched, partly watched or unwatched
- **Series and artist pages** — fanart header, season tabs with episode stills, album covers; delete a whole series, a season, single episodes, an artist or selected albums
- **Overview shelves** — "Watched by everyone", "Biggest first" and "In progress": the obvious candidates to clean up
- **Jellyfin, Plex or both** — someone who uses both servers counts as one person: watched on either one means watched
- **Works offline** — artwork comes from your own *arr and Jellyfin servers and is cached locally; no CDN, no internet lookups (Plex does need plex.tv for sign-in and its user list)
- **Movie management** — browse and delete movies via Radarr
- **Series management** — delete at series, season, or individual episode level via Sonarr
- **Music management** — delete artists, albums, or individual tracks via Lidarr
- **Watch-status filtering** — filter by: watched by all, watched by any, watched by a specific user, or not watched by anyone
- **Seerr requests** — with Seerr connected, filter on titles that were watched by whoever requested them; each poster shows who requested it and when they last watched it
- **Dry-run mode** — enabled by default; preview what would be deleted without touching any files
- **Activity log** — every action is logged with timestamp, type, title, level, and result
- **REST API** — full OpenAPI/Swagger documentation at `/docs`
- **HTMX UI** — responsive web interface (desktop and phone) with no JavaScript framework
- **Jellyfin or Plex sign-in** — log in with your Jellyfin account, or with the Plex account that owns the server; no separate user database

## Stack

- Python 3.11+ · FastAPI · Uvicorn · HTMX · Jinja2 · Pillow · SQLite

## Installation

### Docker (recommended)

1. Copy the example configuration:
   ```bash
   mkdir config
   cp config.yaml.example config/config.yaml
   ```

2. Edit `config/config.yaml` with your service URLs and API keys.

3. Start the container:
   ```bash
   docker compose up -d
   ```

4. Open **http://localhost:8889** in your browser.

### Local development

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt

mkdir -p config
cp config.yaml.example config/config.yaml  # or skip this and use the Settings page

uvicorn app.main:app --reload --port 8889
```

## Configuration

All configuration lives in a single `config.yaml` file mounted at `/config/config.yaml` inside the container (or found at `./config/config.yaml` / `./config.yaml` locally).

```yaml
# Jellyfin and/or Plex: at least one is required
jellyfin:
  url: "http://jellyfin:8096"
  api_key: "your-jellyfin-api-key"

# Plex is easiest to set up through Settings → Sign in with Plex
plex:
  url: "http://plex:32400"
  api_key: "X-Plex-Token of the server owner"
  user_map:                   # optional
    PlexName: JellyfinName    # same person on both servers
    OtherPlexName: "-"        # ignore this Plex user

radarr:
  url: "http://radarr:7878"
  api_key: "your-radarr-api-key"

sonarr:
  url: "http://sonarr:8989"
  api_key: "your-sonarr-api-key"

lidarr:
  url: "http://lidarr:8686"
  api_key: "your-lidarr-api-key"

# Also works with Overseerr and Jellyseerr
seerr:
  url: "http://seerr:5055"
  api_key: "your-seerr-api-key"

# Simulate deletions without touching files (default: true)
dry_run: true

# Prevent re-downloading deleted content (default: true)
add_import_exclusion: true
```

You need Jellyfin or Plex; everything else is optional. Omit an *arr block to disable that tab, or the `seerr` block to hide the requester filter.

### Plex

Open **Settings**, click **Sign in with Plex** and sign in with the account that **owns** the server. Selectarr then lists the LAN and external addresses of your servers, and marks the ones it cannot reach.

- Selectarr reads the watch status of the owner and of everyone the server is shared with.
- Identical Plex and Jellyfin names are treated as the same person. Link different names, or ignore a Plex user, under **Link users**.
- With only Plex connected there is no play status for music and there are no episode stills.

### Who can sign in

The sign-in page offers the servers you connected. Every **Jellyfin** user can sign in and delete media; only Jellyfin administrators can open Settings. With **Plex**, only the account that linked the server can sign in, and it is an administrator. People you share the server with cannot.

### Seerr

With Seerr connected, Movies and Series get the filter **Watched by whoever requested it**. Requesters are matched on their Plex or Jellyfin account. A title is only listed when *everyone* who requested it has watched it (for a series: all of it). Requests by someone Selectarr cannot match are left out, so they are not offered for deletion by mistake.

### Artwork

Posters, fanart and album covers are read from the *arr `MediaCover` folders when you mount the *arr config directories (the same read-only mounts used for API-key auto-discovery, see `docker-compose.yml`). Without those mounts Selectarr fetches them from the *arr API instead; episode stills come from Jellyfin. Scaled copies are cached in `/config/cache/img` — safe to delete, they are rebuilt on demand.

### Finding API keys

- **Jellyfin**: Dashboard → API Keys → Add API Key
- **Plex**: not needed, use **Sign in with Plex**
- **Radarr/Sonarr/Lidarr/Seerr**: Settings → General → API Key

## Usage

1. Navigate to **Movies**, **Series**, or **Music** (or start from a shelf on the Overview).
2. Use the filter dropdown to narrow the list by watch status.
3. Click posters to select them. Open a series or artist for seasons, episodes and albums. Prefer a table? Use the list toggle.
4. Click **Preview deletion** — a confirmation summary appears.
5. Review the list, then click **Confirm — Delete now** (or **Simulate** in dry-run mode).
6. Check the **Logs** tab to review past actions.

### Turning off dry-run

Once you are confident in the configuration, set `dry_run: false` in `config.yaml` and restart the container.

## API

Interactive API documentation is available at:

- **Swagger UI**: http://localhost:8889/docs
- **ReDoc**: http://localhost:8889/redoc
- **Health/status**: http://localhost:8889/status

### Key endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/movies/api` | List movies with watch status |
| POST | `/movies/delete` | Delete selected movies |
| GET | `/series/api` | List series with watch status |
| POST | `/series/delete` | Delete series/season/episodes |
| GET | `/music/api` | List artists |
| POST | `/music/delete` | Delete artist/album/tracks |
| GET | `/logs/api` | Activity log entries |
| GET | `/status` | Service health check |

## Architecture

```
app/
├── main.py            # FastAPI app, lifespan, top-level routes
├── config.py          # config.yaml loader
├── models.py          # Pydantic models for all entities
├── database.py        # SQLite activity log (aiosqlite)
├── services/
│   ├── watch.py       # Combines Jellyfin and Plex watch status per person
│   ├── jellyfin.py    # Jellyfin API client + watch-status helpers
│   ├── plex.py        # Plex API client (per-user watch status)
│   ├── plex_auth.py   # Plex sign-in and server discovery
│   ├── seerr.py       # Seerr API client (who requested what)
│   ├── cache.py       # In-memory cache for slow calls
│   ├── http.py        # Shared HTTP connections
│   ├── images.py      # Artwork lookup, scaling and cache (/img)
│   ├── radarr.py      # Radarr v3 API client
│   ├── sonarr.py      # Sonarr v3 API client
│   └── lidarr.py      # Lidarr v1 API client
├── routers/
│   ├── auth.py        # Sign-in with Jellyfin or Plex
│   ├── settings.py    # Settings page and connection tests
│   ├── movies.py      # Movie routes (browse, confirm, delete)
│   ├── series.py      # Series/season/episode routes
│   ├── music.py       # Artist/album/track routes
│   ├── images.py      # /img artwork route
│   └── logs.py        # Activity log routes
└── templates/
    ├── base.html       # Shared layout with nav
    ├── movies.html     # Movies page
    ├── series.html     # Series grid
    ├── series_detail.html  # Series page (seasons, episodes)
    ├── artist_detail.html  # Artist page (albums)
    ├── music.html      # Music page
    ├── logs.html       # Activity log page
    └── partials/       # HTMX-swapped fragments
```

## Platform support

Prebuilt images for **ARM64** (Raspberry Pi 4) and **AMD64** are published to `ghcr.io/xanderburchartz/selectarr` on every release. To build yourself: `docker buildx build --platform linux/arm64,linux/amd64 .`

## About the port

Port 8889 isn't arbitrary. `X` has ASCII value 88 and `Y` has ASCII value 89 — so 8889 is a small nod to **Xander and Yvonne**, who built Selectarr to manage the media library aboard their sailing boat. Somewhere between anchorages, with a Jellyfin server humming below deck, the need for a tool like this became obvious.

If 8889 conflicts with something else on your system, change the port mapping in `docker-compose.yml` and you're good to go.

## Notes

- Watch status is cached in memory for 5 minutes to reduce API load on large libraries. Plex and Seerr data older than that is shown once more while it is refreshed in the background, for at most 30 minutes. The Radarr and Sonarr lists are cached for a minute; deleting always uses a fresh list.
- If Jellyfin or Plex cannot be reached, watch status is switched off and "Not watched by anyone" stays empty, so incomplete data never makes a title look unwatched.
- Series, season, and episode watch status is computed by aggregating episode-level data from Jellyfin. Series and seasons show a per-user "partial" state when some but not all episodes have been watched. Jellyfin's own series/season `PlayedPercentage` field is not used as it may not update promptly.
- Music play-status correlation requires a MusicBrainz artist ID to be present in both Jellyfin and Lidarr.
- Deleting at season or episode level removes only the files, not the series/season metadata from Sonarr.

# Torstack

A local web app that puts a home media library on one page: search, downloads, safety checks, subtitles and playback. It runs on my own computer, on Windows or Linux, and only answers to that computer.

It connects tools that already do their part well (qBittorrent, Jackett, mpv) and adds the decisions between them. The interface is in European Portuguese.

![Search results with scores and reasons, and the download list with one blocked torrent](docs/search.png)

*Simulated services and open films from the test suite. One result has a hostile name on purpose: the browser test checks that the page never runs it.*

## What it does

- **Explains its choices.** Every result gets a score, and the page shows what added to it and why a result was rejected.
- **Checks before downloading.** A torrent enters paused and starts only if its file list passes. Programs, shortcuts and hidden extensions stay blocked until I decide. When it finishes, the app looks for disguised files and runs the antivirus.
- **Finds subtitles.** It searches OpenSubtitles and SubDL, uses the tracks inside the video, and can sync a subtitle to the audio.
- **Keeps the library in order.** Finished films and series move to their folders, with posters and episode lists from TMDB, and playback resumes where it stopped.
- **Copes with failing sources.** A source that keeps failing is paused, from 5 minutes up to 24 hours, and the page shows the real state of each service.

## How it is built

Python 3.13, FastAPI and [Datastar](https://data-star.dev), with no CDN and no front-end build step. The state of each open page lives on the server. A button sends a POST, the server changes the state, and one event stream sends back the HTML that changed.

```
torstack/
  search/ subtitles/ library/ player/ downloads/    one service per folder, unaware of the page
  app.py                                            creates and connects the services
  web/routes/                                       one button, one route
  web/panels/                                       the state of each view
```

Tests enforce two rules: no module imports from a layer above it, and no file goes over 400 lines.

## Run it

**Windows:** needs Docker Desktop, [uv](https://docs.astral.sh/uv/), and mpv and ffmpeg on the PATH. The services run in containers and the app runs natively. Files go to `D:\Torstack` unless you set `TORSTACK_ROOT`.

```powershell
.\tools\torstack.ps1 setup   # first time: folders, settings and containers
.\tools\torstack.ps1 open    # start everything and open http://localhost:8099
.\tools\torstack.ps1 off     # stop the app and the containers
```

**Linux:** needs qBittorrent and Jackett already running.

```bash
uv sync --no-dev --frozen
.venv/bin/python torstack_app.py
```

Copy `app.example.toml` to `~/.config/torstack/app.toml` to change the defaults. The keys for subtitles and TMDB are optional. More detail, in Portuguese, is in [README-windows.md](README-windows.md).

## Tests

```bash
uv run python -m unittest                           # 147 tests
uv run mypy . && uv run ruff check .
uv run --with playwright python -m tests.browser    # uses the buttons in a headless browser, with simulated services
```

## Use

Torstack hosts and distributes nothing. Use it for content you have the right to download and share.

## License

[MIT](LICENSE)

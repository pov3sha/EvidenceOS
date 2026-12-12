# Environment Inspection Report

Captured at repository initialization on `2026-12-11` for workspace `<workspace-root>`.

## Host Hardware & OS

| Component | Detected Value |
|---|---|
| OS | macOS `27.2` (Build `26B123`, Darwin `27.2.0` `arm64`) |
| CPU | Apple M4 (10 cores) |
| Unified Memory | 16 GiB (`17,179,869,184` bytes) |
| GPU / Accelerator | Apple M4 integrated GPU (Metal, unified memory) |
| Disk (`/`) | 228 GiB total, ~36 GiB available (disk-conscious model & image selection required) |
| Hardware Tier | **Tier B (entry / 16 GB unified memory)** — ~8–10 GB usable for Metal/Ollama alongside OS and Docker Desktop; pull compact high-quality models (`qwen3.5:4b` / `gemma4:e4b` / `qwen3-embedding:0.6b` / `qwen3-reranker:0.6b`) |

## Runtimes & Services

| Tool | Path / Version | Notes |
|---|---|---|
| Git | `/opt/homebrew/bin/git` (`2.51.0`) | Repository initialized fresh |
| Python (system) | `/usr/bin/python3` (`3.9.6`) | Too old for backend (`Python 3.12+` required) |
| Python (Homebrew) | `/opt/homebrew/bin/python3.11` (`3.11.15`) | Will install `uv` / Python `3.12` (and use `python:3.12-slim` in Docker) |
| Node.js / npm | `/opt/homebrew/bin/node` (`v25.2.1`), `npm` (`11.6.2`) | Ready for Vite / React / TypeScript frontend |
| Docker | `/usr/local/bin/docker` (`29.1.5`), Docker Desktop | Running (`linux/aarch64`, 10 CPUs, 7.65 GiB VM RAM) |
| PostgreSQL client | `/opt/homebrew/opt/postgresql@15/bin/psql` (`15.14`) | Database runs in Docker on PostgreSQL 17 with `pgvector` + `pg_textsearch` |
| Ollama | `/usr/local/bin/ollama` (`0.33.3`), `Ollama.app` | Running natively on macOS (`http://127.0.0.1:11434`) for Metal GPU acceleration |
| Make | `/usr/bin/make` | Available |

## Ollama Server Probe (`0.33.3`)

- `GET http://127.0.0.1:11434/api/version` → `{"version":"0.33.3"}`
- `GET http://127.0.0.1:11434/api/tags` → HTTP `200` (0 models currently installed)
- `POST http://127.0.0.1:11434/api/rerank` → HTTP `404` (not natively supported in v0.33.3)
- `POST http://127.0.0.1:11434/v1/systemone` → HTTP `404` (introduced in Ollama v0.35.0; gateway detects availability dynamically and uses Path A cross-encoder logprobs scoring on v0.33.3)
- Local proxy note: `HTTP_PROXY` / `HTTPS_PROXY` may be set in the shell environment; all clients connecting to local Ollama (`127.0.0.1` / `localhost` / `host.docker.internal`) MUST disable HTTP proxy inheritance (`trust_env=False` in `httpx`, `--noproxy '*'` in `curl`).
- Cloud lockdown: `OLLAMA_NO_CLOUD=1` is required in configuration, startup scripts, and Docker Compose; the Ollama gateway also rejects any `-cloud` or `:cloud` tagged model at startup and in Settings.

## Existing Workspace Contents

Directory `<workspace-root>` was empty at start; no pre-existing code required preservation.


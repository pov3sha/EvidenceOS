# Evidence OS — Deployment Guide

## Prerequisites
- Docker & Docker Compose v2
- Local Ollama (`>= 0.33.3`, native on macOS for Metal GPU acceleration; containerized or native on Linux)
- Disk space: ~10–15 GB for Tier B local models + PostgreSQL + Docker images
- Memory: 16 GiB unified RAM (Tier B) or 8–16 GB VRAM (Tier B); 16 GB RAM CPU (Tier A)

## 1. Quick Start (Clean Clone)

```bash
cp .env.example .env
# Edit .env to set strong POSTGRES_PASSWORD and SESSION_SECRET (32+ random bytes)

# 1. Pull local-only Ollama models (OLLAMA_NO_CLOUD=1 enforced)
make models

# 2. Build & start PostgreSQL 17 (pgvector + pg_textsearch), migrations, API, worker, and Caddy proxy
make up
```

Access Evidence OS at `http://127.0.0.1:8080`. On first visit, complete the initial owner setup form (no default credentials exist).

## 2. Platform Profiles

### macOS (Apple Silicon — Recommended Native Metal GPU)
Run Ollama natively (`Ollama.app` or `OLLAMA_NO_CLOUD=1 ollama serve`) so Metal GPU acceleration is active. `deploy/docker-compose.yml` connects containers to `http://host.docker.internal:11434` by default.

### Linux (CPU or NVIDIA GPU)
To run Ollama inside Docker Compose:
```bash
DOCKER_OLLAMA_BASE_URL=http://ollama:11434 docker compose -f deploy/docker-compose.yml --profile ollama-cpu up -d --build
```
For NVIDIA GPU hosts, install `nvidia-container-toolkit` and add GPU device reservations (`driver: nvidia, capabilities: [gpu]`) to the `ollama` service in a Compose override file.

## 3. Offline / Air-Gapped Operation
Once Docker images (`evidence-os-pg:17`, `evidence-os-backend:latest`, `evidence-os-proxy:latest`), Python/Node dependencies, and local Ollama models (`make models`) are cached:
- Disconnect outbound internet completely.
- All frontend fonts (`Newsreader`, `Inter`, `JetBrains Mono`) are self-hosted inside the static bundle.
- All AI inference (embeddings, cross-encoder reranking, generation, independent verification, SQL generation, vision OCR) executes 100% locally via Ollama with `OLLAMA_NO_CLOUD=1`.
- Neither PostgreSQL nor Ollama is exposed publicly (`127.0.0.1` loopback bindings only).


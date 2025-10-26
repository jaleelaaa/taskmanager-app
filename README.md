# Task Manager App (React + Flask + Postgres + Redis)

A simple full‑stack task manager:
- Frontend: React (Vite) served by Nginx
- Backend: Flask API served by Gunicorn
- Data: PostgreSQL
- Cache: Redis

## Quick Start (Docker)

- Build and start: `docker-compose up --build`
- App: `http://localhost:3000`
- API (via Nginx proxy):
  - Health: `http://localhost:3000/api/health`
  - Tasks: `GET/POST http://localhost:3000/api/tasks`

Compose includes healthchecks for backend and frontend; `frontend` waits on a healthy `backend`.

## Local Development (without Docker)

Backend
- Requirements: Python 3.12+, Postgres, Redis
- Install deps: `cd backend && python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt`
- Env (example):
  - `DB_HOST=localhost`
  - `DB_NAME=taskdb`
  - `DB_USER=postgres`
  - `DB_PASSWORD=postgres`
  - `REDIS_HOST=localhost`
  - Optional: `FLASK_DEBUG=1`
- Run: `python backend/app.py`

Database/Cache (locally)
- Easiest is to run them with Docker: `docker-compose up db redis`
- Or use local services and point `DB_HOST`/`REDIS_HOST` to `localhost`.

Frontend
- Requirements: Node 20+
- Install deps: `cd frontend && npm ci`
- Start dev server: `npm run dev`
- API base is same‑origin `/api` and Vite dev server proxies to `http://localhost:5000` (see `frontend/vite.config.js`).

## Configuration Notes

- Frontend build uses `frontend/.env` with `VITE_API_URL=/api` (baked at build time), and Nginx proxies `/api` → `http://backend:5000` in Docker.
- Backend runs with Gunicorn by default (2 workers). Tune via `WEB_CONCURRENCY` env.
- Backend port is configurable via `PORT` env (default 5000).

## API Endpoints (Backend)

- `GET /health` → `{ "status": "healthy" }`
- `GET /tasks` → list tasks
- `POST /tasks` → `{ title: string }` creates a task
- `PUT /tasks/:id` → toggle completion `{ completed: boolean }`
- `DELETE /tasks/:id` → delete task

In Docker, access via `/api/...` on the frontend’s origin.

## Troubleshooting

- Frontend builds require Node 20+; Dockerfile already uses Node 20. For local dev, upgrade Node if needed.
- If frontend can’t reach API in Docker, ensure Nginx proxy is active and `backend` is healthy. Check logs:
  - `docker-compose logs -f frontend`
  - `docker-compose logs -f backend`
- DB connection errors: verify `db` service is healthy and env vars are correct. The app initializes schema on start.

## Useful Commands

- Run stack: `docker-compose up --build`
- Tail logs: `docker-compose logs -f backend`
- Rebuild only backend: `docker-compose up -d --build backend`
- Local frontend dev: `cd frontend && npm run dev`


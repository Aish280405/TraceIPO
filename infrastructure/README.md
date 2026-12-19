# Infrastructure

* `../docker-compose.yml`: development stack (db, redis, init, backend, worker, frontend).
* `docker-compose.prod.yml`: override that uses the `prod` image targets, drops bind mounts, and stops publishing the database port.
* Dockerfiles live beside their code: `backend/Dockerfile` (targets `dev`, `prod`) and `frontend/Dockerfile` (targets `dev`, `prod`; `prod` is nginx with an `/api` proxy, see `frontend/nginx.conf`).

Not included yet: TLS, rate limiting, log shipping, backups, and managed-service Terraform. See `docs/architecture.md`.

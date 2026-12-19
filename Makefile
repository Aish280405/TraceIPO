.PHONY: setup up down logs test test-backend test-frontend lint migrate seed smoke migration

setup:            ## create .env and generate secrets
	./scripts/bootstrap.sh

up:               ## build and start the full stack
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f

migrate:
	docker compose run --rm init alembic upgrade head

seed:
	docker compose run --rm init python -m app.scripts.seed

migration:        ## make migration m="message" : autogenerate a new Alembic revision
	docker compose run --rm init alembic revision --autogenerate -m "$(m)"

test: test-backend test-frontend

test-backend:
	docker compose run --rm backend pytest

test-frontend:
	docker compose run --rm frontend npm run test

lint:
	docker compose run --rm backend ruff check app tests
	docker compose run --rm frontend npm run typecheck

smoke:            ## end-to-end check against the running stack
	./tests/smoke/smoke.sh

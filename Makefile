.PHONY: help install test coverage lint up down prod logs migrate shell

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-15s\033[0m %s\n", $$1, $$2}'

install: ## Install all dependencies (dev + prod)
	uv sync

test: ## Run the full test suite
	uv run pytest -v

coverage: ## Run tests with branch coverage report
	uv run pytest --cov=vault --cov=config --cov-report=term-missing --cov-branch -q

lint: ## Run ruff linter and formatter check
	uv run ruff check .
	uv run ruff format --check .

format: ## Auto-format code with ruff
	uv run ruff format .
	uv run ruff check --fix .

up: ## Start development environment (Docker Compose)
	docker compose up --build

down: ## Stop development environment
	docker compose down

prod: ## Start production environment
	docker compose -f compose.prod.yaml up --build -d

prod-down: ## Stop production environment
	docker compose -f compose.prod.yaml down

logs: ## Tail logs from all services
	docker compose logs -f

migrate: ## Run database migrations
	uv run python manage.py migrate

shell: ## Open Django shell
	uv run python manage.py shell

secret-key: ## Generate a secure SECRET_KEY for production
	@python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"

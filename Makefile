-include .env
export

.PHONY: install dev worker docker-build docker-run-api docker-run-worker migrate migration jwt-key test test-db lint typecheck format upgrade openapi docs-check
.PHONY: skills skills-scan skills-check
.PHONY: contract-check new-project check-new-project  # scaffold-only

install:
	uv sync
	@$(MAKE) --no-print-directory skills

# Only link skills reviewed for this project. Scan transitive dependencies separately.
LIBRARY_SKILLS := uvx library-skills@0.0.22
PROJECT_SKILLS := fastapi typer

# Library Skills may skip a hand-authored directory or report an absent skill as new.
define check_skill_links
	for root in .agents/skills .claude/skills; do \
		for skill in $(PROJECT_SKILLS); do \
			dir="$$root/$$skill"; \
			if test -e "$$dir" && ! test -L "$$dir"; then \
				echo "Local copy at $$dir. Move it aside before running make skills."; exit 1; \
			fi; \
			test -f "$$dir/SKILL.md" || { echo "Missing $$dir/SKILL.md. Run make install."; exit 1; }; \
		done; \
		test -f "$$root/fastapi/references/upgrading.md" || { echo "Missing FastAPI upgrade guide in $$root."; exit 1; }; \
	done
endef

skills:
	$(LIBRARY_SKILLS) install $(addprefix --skill ,$(PROJECT_SKILLS)) --yes --claude
	@$(check_skill_links)

skills-scan:
	$(LIBRARY_SKILLS) scan --all

skills-check:
	@$(check_skill_links)
	$(LIBRARY_SKILLS) --check $(addprefix --skill ,$(PROJECT_SKILLS)) --claude

# Which service the service-level targets act on (dev, worker, migration): services/<name>.
SERVICE ?= auth
PORT ?= 8000

# Starts one service's API with hot reload: make dev [SERVICE=example PORT=8100]
dev:
	uv run fastapi dev --entrypoint services.$(SERVICE).main:app --host 0.0.0.0 --port $(PORT)

# Starts one service's worker with the roles .env switches on: make worker [SERVICE=example]
worker:
	uv run python -m services.$(SERVICE).worker

docker-build:
	docker build -t dexter-python:latest .

# Applies every pending migration: every service's and Procrastinate's (a branch each,
# hence "heads"). Run it before starting a new version of any API or worker.
migrate:
	uv run alembic upgrade heads

# Writes a new revision of one service from the difference between its models and the
# database, which must be migrated first. Read it before committing: autogenerate misses
# some changes. A service's first revision starts its branch, in services/<name>/migrations/versions
# (listed in version_locations in pyproject.toml).
#   make migration SERVICE=billing NAME=add_orders
migration:
	@test -n "$(NAME)" || { echo "Usage: make migration SERVICE=<service> NAME=<slug>"; exit 1; }
	@if ls services/$(SERVICE)/migrations/versions/*.py >/dev/null 2>&1; then \
		uv run alembic -x service=$(SERVICE) revision --autogenerate --head $(SERVICE)@head -m "$(NAME)"; \
	else \
		uv run alembic -x service=$(SERVICE) revision --autogenerate --head base --branch-label $(SERVICE) \
			--version-path services/$(SERVICE)/migrations/versions -m "$(NAME)"; \
	fi

# Prints a new Ed25519 token signing key (PEM on stdout; public key, key ID and the
# single-line form for JWT_PRIVATE_KEY on stderr). Write to a file instead:
#   uv run python scripts/jwt_key.py --out <file>
jwt-key:
	@uv run python scripts/jwt_key.py --one-line

# scaffold-only:begin
# Creates a new project from this scaffold in DIR: a copy of the working tree
# (nothing git ignores), renamed throughout, with a fresh git repository.
#   make new-project NAME=shop DIR=../shop [TITLE="Shop"]
new-project:
	@python3 scripts/new_project.py --name "$(NAME)" --dir "$(DIR)" $(if $(TITLE),--title "$(TITLE)")

# Creates a project in a temporary directory and fails if anything of the
# scaffold is left in it (scripts/new_project.py --check).
check-new-project:
	@python3 scripts/new_project.py --check
# scaffold-only:end

test:
	uv run pytest -v

# The repositories are tested against a real PostgreSQL: a throwaway container,
# removed afterwards. `make test` skips these tests unless TEST_DATABASE_URL
# points at a server.
test-db:
	@./scripts/test-db.sh

lint:
	uvx ruff check .
	uvx ruff format --check .
	@$(MAKE) --no-print-directory typecheck
	@$(MAKE) --no-print-directory docs-check
	@$(MAKE) --no-print-directory check-new-project  # scaffold-only

# mypy in strict mode over the application code; which paths is set in pyproject.toml.
typecheck:
	uv run mypy

format:
	uvx ruff check . --fix && uvx ruff format .

upgrade:
	uv lock --upgrade
	uv run python scripts/sync_pyproject_versions.py
	uv lock
	@$(MAKE) --no-print-directory install

# scaffold-only:begin
# Compares docs/api/contract.yaml with the copies in sibling scaffold checkouts.
# The file must be byte-identical in every backend scaffold; absent siblings are skipped.
contract-check:
	@status=0; for repo in dexter-full dexter-go dexter-python dexter-vite dexter-frontend; do \
		f=../$$repo/docs/api/contract.yaml; \
		[ -f "$$f" ] || continue; \
		if cmp -s docs/api/contract.yaml "$$f"; then echo "✅ same as $$repo"; \
		else echo "❌ differs from $$f"; status=1; fi; \
	done; exit $$status
# scaffold-only:end

# Exports the OpenAPI definition of each service into docs/api, one line per service.
# Nothing is started. The optional features are switched on for the export, so the
# definition covers their routes whatever the local .env says.
openapi:
	MCP_ENABLED=true MCP_OAUTH_ENABLED=true uv run python scripts/export_openapi.py services.auth.main:app docs/api/客户端/openapi.json
	uv run python scripts/export_openapi.py services.example.main:app docs/api/example服务/openapi.json

# Checks docs/ against the code: the layout, paths that no longer exist, routes
# and business domains that have no document. It uses the checker of the
# dx-docs skill when that is installed for one of the agents, and is skipped
# otherwise, so a machine without the skill is not blocked.
DOCS_PY := $(firstword $(wildcard \
	$(HOME)/.claude/skills/dx-docs/scripts/docs.py \
	$(HOME)/.agents/skills/dx-docs/scripts/docs.py \
	$(HOME)/.gemini/config/skills/dx-docs/scripts/docs.py))

docs-check:
	@if [ -n "$(DOCS_PY)" ]; then python3 "$(DOCS_PY)" check --strict; \
	else echo "docs-check skipped: the dx-docs skill is not installed"; fi

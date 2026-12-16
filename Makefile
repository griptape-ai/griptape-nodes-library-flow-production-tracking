SHELL := /bin/bash

LIBRARY_JSON := flow_production_tracking/griptape_nodes_library.json
# The workflows need the standard library's nodes and dependencies, in an env of their own.
# STANDARD is a checkout of griptape-nodes-library-standard.
STANDARD ?= ../griptape-nodes-library-standard
WF := UV_PROJECT_ENVIRONMENT=.venv-workflows GTN_STANDARD_LIBRARY=$(STANDARD)/griptape_nodes_library.json uv run --python 3.12 --with $(STANDARD)
# scripts/changelog.py writes CHANGELOG.md, and mdformat would lowercase its link labels.
MD_FILES := $(filter-out CHANGELOG.md,$(wildcard *.md))

.PHONY: version/get
version/get: ## Get version.
	@jq -r '.metadata.library_version' $(LIBRARY_JSON)

.PHONY: version/set
version/set: changelog/assert-committed ## Set version. Usage: make version/set v=1.2.3
	@jq --indent 4 --arg v "$(v)" '.metadata.library_version = $$v' $(LIBRARY_JSON) > $(LIBRARY_JSON).tmp
	@mv $(LIBRARY_JSON).tmp $(LIBRARY_JSON)
	@make version/commit

.PHONY: version/patch
version/patch: changelog/assert-committed ## Bump patch version.
	@CURRENT=$$($(MAKE) --no-print-directory version/get); \
	IFS='.' read -r major minor patch <<< "$$CURRENT"; \
	NEW_VERSION="$${major}.$${minor}.$$((patch + 1))"; \
	jq --indent 4 --arg v "$$NEW_VERSION" '.metadata.library_version = $$v' $(LIBRARY_JSON) > $(LIBRARY_JSON).tmp; \
	mv $(LIBRARY_JSON).tmp $(LIBRARY_JSON); \
	echo "Bumped to $$NEW_VERSION"
	@make version/commit

.PHONY: version/minor
version/minor: changelog/assert-committed ## Bump minor version.
	@CURRENT=$$($(MAKE) --no-print-directory version/get); \
	IFS='.' read -r major minor patch <<< "$$CURRENT"; \
	NEW_VERSION="$${major}.$$((minor + 1)).0"; \
	jq --indent 4 --arg v "$$NEW_VERSION" '.metadata.library_version = $$v' $(LIBRARY_JSON) > $(LIBRARY_JSON).tmp; \
	mv $(LIBRARY_JSON).tmp $(LIBRARY_JSON); \
	echo "Bumped to $$NEW_VERSION"
	@make version/commit

.PHONY: version/major
version/major: changelog/assert-committed ## Bump major version.
	@CURRENT=$$($(MAKE) --no-print-directory version/get); \
	IFS='.' read -r major minor patch <<< "$$CURRENT"; \
	NEW_VERSION="$$((major + 1)).0.0"; \
	jq --indent 4 --arg v "$$NEW_VERSION" '.metadata.library_version = $$v' $(LIBRARY_JSON) > $(LIBRARY_JSON).tmp; \
	mv $(LIBRARY_JSON).tmp $(LIBRARY_JSON); \
	echo "Bumped to $$NEW_VERSION"
	@make version/commit

.PHONY: version/commit
version/commit: ## Roll the changelog into the version, then commit both.
	@uv run --no-project python scripts/changelog.py roll $$($(MAKE) --no-print-directory version/get) --allow-empty
	@git commit -m "chore: bump v$$($(MAKE) --no-print-directory version/get)" -- $(LIBRARY_JSON) CHANGELOG.md changelog.d

# The roll overwrites CHANGELOG.md and deletes the entry files, and the bump commits whatever it left,
# so an entry still being written would ship half-finished or be lost. The library JSON is covered too:
# a bump whose roll failed leaves the new version there, and bumping again from it skips a version.
.PHONY: changelog/assert-committed
changelog/assert-committed:
	@git diff --quiet HEAD -- $(LIBRARY_JSON) CHANGELOG.md changelog.d \
		&& test -z "$$(git ls-files --others --exclude-standard -- changelog.d)" \
		|| { echo "flow_production_tracking/griptape_nodes_library.json, CHANGELOG.md, or changelog.d holds changes that are not committed."; \
			echo "Commit or stash them first. If a version bump stopped partway, undo it with:"; \
			echo "  git restore flow_production_tracking/griptape_nodes_library.json CHANGELOG.md changelog.d"; exit 1; }

.PHONY: version/publish
version/publish: ## Create and push git tags.
	@git fetch --tags --force
	@git tag "v$$($(MAKE) --no-print-directory version/get)"
	@git tag stable -f
	@git push origin "v$$($(MAKE) --no-print-directory version/get)"
	@git push -f origin stable

.PHONY: deps/sync
deps/sync: ## Sync pip_dependencies in the library JSON from pyproject.toml.
	@uv run python -c "\
import tomllib, json; \
pyproject = tomllib.load(open('pyproject.toml', 'rb')); \
deps = [d for d in pyproject['project']['dependencies'] if not d.startswith('griptape-nodes')]; \
lib = json.load(open('$(LIBRARY_JSON)')); \
lib['metadata'].setdefault('dependencies', {})['pip_dependencies'] = deps; \
open('$(LIBRARY_JSON)', 'w').write(json.dumps(lib, indent=4) + '\n'); \
print(f'Synced {len(deps)} dependencies to $(LIBRARY_JSON)')"

.PHONY: install
install: ## Install all dependencies.
	@make install/all

.PHONY: install/core
install/core: deps/sync ## Install core dependencies.
	@uv sync

.PHONY: install/all
install/all: deps/sync ## Install all dependencies.
	@uv sync --all-groups --all-extras

.PHONY: install/dev
install/dev: ## Install dev dependencies.
	@uv sync --group dev

.PHONY: install/test
install/test: ## Install test dependencies.
	@uv sync --group test

.PHONY: gen/sdk
gen/sdk: ## Generate the Griptape Cloud SDK.
	@uv run scripts/gen_sdk.py

.PHONY: lint
lint: ## Lint project.
	@uv run ruff check --fix

.PHONY: format
format: ## Format project.
	@uv run ruff format
	@uv run mdformat .github flow_production_tracking $(MD_FILES)

.PHONY: fix
fix: ## Fix project.
	@make format
	@uv run ruff check --fix --unsafe-fixes

.PHONY: test
test: ## Unit tests against a fake Shotgun (no site needed), then the FilterBuilder widget tests (needs Chrome).
	@uv run pytest -q
	@sh flow_production_tracking/widgets/FilterBuilder/run_tests.sh

.PHONY: test/unit
test/unit: ## Unit tests only.
	@uv run pytest -q

.PHONY: test/live
test/live: ## Tests against a real site. Needs FLOW_TEST_PROJECT and FLOW_TEST_PROJECT_ID; writes only there and retires what it makes.
	@uv run pytest -q -m live -s

.PHONY: e2e
e2e: ## Real in-process engine: load the library, build flows, dry run then execute in FLOW_TEST_PROJECT, save and reopen.
	@uv run python scripts/engine_e2e.py

.PHONY: build-workflows
build-workflows: ## Rebuild flow_production_tracking/workflows/*.py through engine requests (no secrets, no site data).
	@$(WF) python scripts/build_workflows.py

.PHONY: workflows
workflows: ## Run every workflow headless in FLOW_TEST_PROJECT: dry run, execute, check, clean up.
	@set -o pipefail; $(WF) python scripts/run_workflows.py 2>&1 | grep --line-buffered -E '^(===|PASS|FAIL|workflows:|  agent|restored|[a-z_]+: cleanup)'

.PHONY: seed
seed: ## Make the demo data in FLOW_TEST_PROJECT (see scripts/seed_sandbox.py). Idempotent.
	@uv run python scripts/seed_sandbox.py seed

.PHONY: unseed
unseed: ## Retire the demo data from FLOW_TEST_PROJECT. Revivable from the trash.
	@uv run python scripts/seed_sandbox.py unseed

.PHONY: check
check: check/format check/lint check/types check/spell check/changelog ## Run all checks.

.PHONY: check/format
check/format:
	@uv run ruff format --check
	@uv run mdformat --check .github flow_production_tracking $(MD_FILES)

.PHONY: check/lint
check/lint:
	@uv run ruff check

.PHONY: check/types
check/types:
	@uv run pyright .

.PHONY: check/spell
check/spell:
	@uv run typos

.PHONY: check/changelog
check/changelog: ## Check CHANGELOG.md and the changelog.d entries follow Keep a Changelog, and the newest section is library_version.
	@uv run --no-project python scripts/changelog.py check --version $$($(MAKE) --no-print-directory version/get)

.PHONY: changelog
changelog: ## Print [Unreleased] as the next version will show it, changelog.d entries folded in.
	@uv run --no-project python scripts/changelog.py render

.DEFAULT_GOAL := help
.PHONY: help
help: ## Print Makefile help text.
	@# Matches targets with a comment in the format <target>: ## <comment>
	@# then formats help output using these values.
	@grep -E '^[a-zA-Z_\/-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	| awk 'BEGIN {FS = ":.*?## "}; \
		{printf "\033[36m%-12s\033[0m%s\n", $$1, $$2}'

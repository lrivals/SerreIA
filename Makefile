# Development environment (docs/08). `make setup` needs uv; without it, see the pip fallback.
# Python of the project without activating the venv (docs/18 O6): an active venv first, then
# .venv/bin/python, else `uv run python`. `make … PY=…` still overrides it (the CI does).
ifdef VIRTUAL_ENV
PY ?= python
else ifneq ($(wildcard .venv/bin/python),)
PY ?= .venv/bin/python
else
PY ?= uv run python
endif
EXTRAS ?= --extra vision --extra notebook --extra backend --extra controle

setup:
	uv sync $(EXTRAS)

check-env:
	$(PY) -m tools.check_env

# After the NVIDIA driver: replaces the CPU build of torch by the PyPI one (CUDA on Linux,
# with its nvidia-* runtime wheels; no CUDA Toolkit needed).
cuda-torch:
	$(PY) -m pip uninstall -y torch torchvision
	$(PY) -m pip install torch torchvision
	$(PY) -c "import torch; print(torch.__version__, torch.cuda.is_available())"

test:
	$(PY) -m pytest -q

# What the CI runs (docs/18 O1, .github/workflows/ci.yml), except PostgreSQL and the firmware.
ci:
	$(PY) -m ruff format --check . && $(PY) -m ruff check .
	$(PY) -m tools.notebooks.build --check
	$(PY) -m pytest -q
	$(MAKE) scenario NOM=sonde_muette_chauffage
	$(MAKE) openapi && git diff --exit-code frontend/src/api
	cd frontend && npm run typecheck && npm run lint && npm run format:check && npm run test:coverage \
		&& npm run build && npm run check-bundle

# Database tests on a throwaway TimescaleDB (docs/18 D6).
PG_TEST := serreia-test-pg
test-pg:
	docker run -d --rm --name $(PG_TEST) -e POSTGRES_USER=serreia -e POSTGRES_PASSWORD=serreia \
		-e POSTGRES_DB=serreia_test -p 127.0.0.1:55439:5432 timescale/timescaledb:2.17.2-pg16
	until docker exec $(PG_TEST) pg_isready -h localhost -U serreia -d serreia_test; do sleep 1; done
	SERREIA_TEST_PG=postgresql+psycopg://serreia:serreia@localhost:55439/serreia_test \
		$(PY) -m pytest -q tests/test_ingestion_sim.py tests/test_migrations.py tests/test_series.py \
		tests/test_api_requetes.py tests/test_grafana.py; r=$$?; \
		docker stop $(PG_TEST); exit $$r

# Accounts, ACL and bridge against real mosquitto brokers in Docker (docs/18 M2).
.PHONY: test-broker
test-broker:
	SERREIA_TEST_BROKER=1 $(PY) -m pytest -q tests/test_mqtt_auth.py tests/test_mqtt_pont.py

# Firmware (firmware/README.md): native tests, then every node compiled, nothing flashed.
# Needs firmware/include/secrets.h with an OTA password.
PIO ?= pio
firmware:
	cd firmware && $(PIO) test -e native && $(PIO) run

# ranges.h and contract.h of the firmware, generated from common/mqtt (docs/18 M4).
firmware-tables:
	$(PY) -m tools.gen_firmware_tables

lint:
	$(PY) -m ruff format . && $(PY) -m ruff check .

# Every pre-commit hook on the whole repository (docs/18 O3, .pre-commit-config.yaml).
pre-commit:
	$(PY) -m pre_commit run --all-files

mlflow:
	$(PY) -m mlflow ui --backend-store-uri sqlite:///mlruns/mlflow.db

# Harvest on the PC of the outputs copied to the Drive by the Colab notebooks
# (drive_data.sync_all, PeriodicSync; docs/data-drive.md): summaries, logs, tables and
# figures, without weights or checkpoints. `make harvest-all` also takes the checkpoints.
# Both end with `make runs-report`.
RUNS_REMOTE ?= gdrive:SerreIA/runs
OUTPUTS := runs reports mlruns/colab

harvest:
	for d in $(OUTPUTS); do rclone copy $(RUNS_REMOTE)/$$d $$d --include '*.json' \
		--include '*.csv' --include '*.md' --include '*.png' --include '*.txt' --include '*.db'; done
	$(MAKE) runs-report

harvest-all:
	for d in $(OUTPUTS); do rclone copy $(RUNS_REMOTE)/$$d $$d --progress; done
	$(MAKE) runs-report

# reports/runs.md: every MLflow run of mlruns/mlflow.db (PC) and mlruns/colab/mlflow.db
# (Colab), with its key parameters and main metrics (docs/18 V8). Read-only on the bases.
runs-report:
	$(PY) -m tools.runs_report

# Printed parts (docs/20): STEP + STL of every part in hardware/build/; one part:
# make hardware PIECES=clip_bache. FreeCAD: apt (freecadcmd) or snap (freecad.cmd, whose /tmp
# is private: keep the output under $$HOME). Labels of the emplacements from serre.yaml.
FREECAD ?= $(shell command -v freecadcmd || command -v freecad.cmd || echo freecadcmd)
PIECES ?=
# FreeCAD 1.1 no longer runs a script given as an argument: run it with -c.
FREECAD_RUN = $(FREECAD) -c "import runpy; runpy.run_path('$(CURDIR)/hardware/build.py', run_name='__main__')"

hardware:
	SERREIA_PIECES=$(PIECES) $(FREECAD_RUN)

etiquettes:
	$(PY) -m tools.hardware.etiquettes

# Phase 1 notebooks, regenerated from tools/notebooks/build.py.
notebooks:
	python -m tools.notebooks.build

# Greenhouse labeling loop (docs/18 V11, docs/15 C2): uncertain captures -> Label Studio tasks,
# Label Studio JSON export -> data/serre/, then data/yolo/ and data/index.parquet rebuilt.
# make serre-import EXPORT=project-1-at-….json ; journal: data/serre/journal.jsonl
ARCHIVE ?= edge/archive
EXPORT ?=
serre-selection:
	$(PY) -m vision.labeling.serre_loop selectionner --archive $(ARCHIVE)

serre-import:
	@test -n "$(EXPORT)" || { echo "EXPORT=<export Label Studio .json> requis"; exit 1; }
	$(PY) -m vision.labeling.serre_loop importer $(EXPORT) --archive $(ARCHIVE)

serre-dataset:
	$(PY) -m vision.labeling.serre_loop construire --workers 8

# Server stack (docs/09 §7): TimescaleDB + Grafana (+ mosquitto for development).
# Database URL: $$SERREIA_DB, default postgresql+psycopg://serreia:serreia@localhost:5432/serreia
COMPOSE := docker compose -f backend/docker-compose.yml --profile broker

stack-up:
	$(COMPOSE) up -d

stack-down:
	$(COMPOSE) down

# HTTPS proxy of the UI for the phones (docs/18 U6): the PWA only installs over HTTPS.
# HOTE: name or IP of this PC on the LAN (default <hostname>.local); API with a password.
.PHONY: https-up https-down https-ca
https-up:
	tools/https.sh up $(HOTE)

https-ca:
	tools/https.sh ca

https-down:
	tools/https.sh down

db-init:
	$(PY) -m backend.db.seed

# Alembic (docs/09 §7): every start runs `upgrade head` (init_db); `db-migrate` does it
# alone. After a change of backend/db/models.py: make db-revision MSG="ajout colonne x",
# then reread the generated file in backend/db/migrations/versions/. URL: $$SERREIA_DB.
ALEMBIC := $(PY) -m alembic -c alembic.ini

db-migrate:
	$(ALEMBIC) upgrade head

db-revision:
	$(ALEMBIC) revision --autogenerate -m "$(MSG)"

db-check:
	$(ALEMBIC) check

ingest:
	$(PY) -m backend.ingestion

# HTTP API and web UI (docs/12): every route under /api, WS /ws/live, the built front on
# the same port; agent (docs/11; `--agent none` without it). SERREIA_UI_PASSWORD protects
# the whole API and the WS, SERREIA_UPLOAD_TOKEN the upload of the captures (docs/18 A2).
api:
	$(PY) -m backend.api

# The UI without broker nor Pi: simulator + controller behind the API (docs/12 §5), the
# last 24 h caught up at start. PANNE=maladie:z1-A1/tomate/maladie/mildiou@15 for a proposal.
# SCENARIO=journee: a scripted scenario (docs/16) watched live from its start, ACCEL=60.
api-sim:
ifdef SCENARIO
	rm -f data/serre_sim_$(SCENARIO).db
	$(PY) -m backend.api --mqtt sim --db sqlite:///data/serre_sim_$(SCENARIO).db \
		--scenario $(SCENARIO) --accel $(or $(ACCEL),60) $(if $(PANNE),--panne $(PANNE))
else
	$(PY) -m backend.api --mqtt sim --db sqlite:///data/serre_sim.db $(if $(PANNE),--panne $(PANNE))
endif

# Web front (docs/12, frontend/): `front-dev` with `make api` or `make api-sim` alongside
# (Vite proxies /api and /ws to :8000); `front-build` for `make api` to serve it.
front-install:
	cd frontend && npm ci

front-dev:
	cd frontend && npm run dev

front-build:
	cd frontend && npm run build

front-test:
	cd frontend && npm run typecheck && npm test

# Release artefacts (docs/18 O4), the same as .github/workflows/release.yml: wheel, front
# tarball and SHA256SUMS in dist/, at the version of pyproject.toml (tools/artefacts.sh).
# Installed on the Pi by edge/install_release.sh vX.Y.Z --depuis dist/.
artefacts:
	cd frontend && npm run build
	PYTHON="$(PY)" tools/artefacts.sh dist

# Pixel-art atlas of the game view (docs/13 §2): sprites-src/sprites.json + cut sprites →
# frontend/public/sprites/atlas.{png,json} and frontend/src/game/catalogue.gen.json.
sprites:
	$(PY) tools/construire_atlas.py

# OpenAPI schema of the backend → TypeScript types of the front.
openapi:
	$(PY) -m backend.api --openapi frontend/src/api/openapi.json
	cd frontend && npm run gen:api

# Playwright journey against the API with a simulated greenhouse (browser: npx playwright install chromium).
e2e:
	cd frontend && npm run build && npx playwright test

# Reference questions of the agent (docs/11 §6, docs/18 G5) with Claude: real API calls,
# tokens spent; report in reports/agent-eval.md. Q=led-2h for one question (or a list);
# MODELE="claude-sonnet-5-5 claude-opus-5-5" EFFORT="medium high" compares each pair;
# HISTORIQUE=data/scenarios/mildiou on the simulated history (docs/16, `make scenario-figer`).
# Without credentials (ANTHROPIC_API_KEY or `ant auth login`): stops at once, exit code 2.
# FACTICE=1: offline fake LLM (no API call): checks the campaign and the report, not the agent.
agent-eval:
	$(PY) -m backend.agent.eval $(if $(Q),--question $(Q)) $(if $(MODELE),--modele $(MODELE)) $(if $(EFFORT),--effort $(EFFORT)) $(if $(HISTORIQUE),--historique $(HISTORIQUE)) $(if $(FACTICE),--factice)

# Action tree of the last 24 h in the terminal (docs/10 §6); ZONE=z1 for one zone.
arbre:
	$(PY) -m backend.traceability $(if $(ZONE),--zone $(ZONE))

# Versioned serre.yaml rebuilt from the database (docs/09 §8), in data/serre_config/.
# INSTALL=<path> installs it for a local controller (not over the tracked example),
# PI_CONFIG=pi@serre.local:SerreIA/edge/controller/serre.yaml copies it to the Pi.
config-export:
	$(PY) -m backend.config.export $(if $(INSTALL),--install $(INSTALL)) $(if $(PI_CONFIG),--rsync $(PI_CONFIG))

# The last 24 h simulated at full speed and ingested (no broker), then the dashboard.
sim-demo:
	$(PY) -m backend.ingestion --sim --duree-h 24 --debut $$(date -u -d '-24 hours' +%Y-%m-%dT%H:%M:%S+00:00)

# Scripted scenarios (docs/16), NOM=journee|mildiou|sonde_muette_chauffage|redemarrage_controleur|
# controleur_plante|controleur_fige|broker_coupe|config_a_chaud|hiver_gel|canicule|physique_ete|
# botrytis_nuit|stade_auto|arrosage_substrat. `scenario`: replayed at full speed and checked against
# sim/scenarios/<nom>.attendus.yaml; `scenario-figer`: frozen history in
# data/scenarios/<nom>/ (SQLite, report) and its game view (/jeu?demo=<nom>);
# `api-historique`: the API, UI and agent on that history (clock stopped at its end).
NOM ?= journee

scenario:
	$(PY) -m sim --scenario $(NOM) --mqtt none --accel 0

scenario-figer:
	$(PY) -m sim --scenario $(NOM) --figer data/scenarios/$(NOM)
	cp data/scenarios/$(NOM)/serre-demo.json frontend/public/demo/scenario-$(NOM).json

api-historique:
	$(PY) -m backend.api --historique data/scenarios/$(NOM)

# Real-time simulator + controller on the broker (run `make ingest` alongside).
sim-live:
	$(PY) -m sim --avec-controleur

.PHONY: artefacts setup check-env cuda-torch test ci test-pg firmware firmware-tables lint pre-commit mlflow harvest harvest-all runs-report notebooks serre-selection serre-import serre-dataset stack-up stack-down db-init db-migrate db-revision db-check ingest api api-sim front-install front-dev front-build front-test openapi e2e agent-eval arbre config-export sim-demo sim-live scenario scenario-figer api-historique hardware etiquettes

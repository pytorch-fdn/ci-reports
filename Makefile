# SPDX-FileCopyrightText: 2026 The Linux Foundation
#
# SPDX-License-Identifier: Apache-2.0

YEAR_MONTH ?= 2026-07
OP_ACCOUNT ?= pytorch.1password.com
# STRICT=1 makes the snapshot/publish steps fail on any month they would
# otherwise skip with a warning, so CI never deploys a partial site.
STRICT_FLAG = $(if $(STRICT),--strict)

.PHONY: help sync focus clickhouse ci-metrics ci-metrics-snapshot render render-all report sheet-import snapshot publish serve deploy deploy-site upload-data download-data test lint clean

help:
	@echo "Targets (override with e.g. make report YEAR_MONTH=2026-08):"
	@echo "  sync         - uv sync (install deps into .venv/)"
	@echo "  focus        - extract LF data from the AWS FOCUS export (needs AWS_PROFILE;"
	@echo "                 FOCUS_EXTRA_PROFILES for extra accounts' buckets, see README)"
	@echo "  clickhouse   - extract Meta/AMD/Intel-jobs slices from ClickHouse"
	@echo "  ci-metrics   - extract CI Metrics slices (PRs, jobs, runtime by workflow) for YEAR_MONTH"
	@echo "  ci-metrics-snapshot - build/update data/ci_metrics_snapshot.json"
	@echo "  render       - render data/<YEAR_MONTH>/report.html from already-extracted data"
	@echo "  render-all   - build both snapshots, then re-render every month (publish runs this)"
	@echo "  report       - focus + clickhouse + render, the full pipeline"
	@echo "  sheet-import - backfill pre-FOCUS months from data/ternary/*.csv"
	@echo "  snapshot     - build/update data/trend_snapshot.json across all extracted months"
	@echo "  publish      - assemble the Workers-Static-Assets-ready site into data/site/"
	@echo "                 (STRICT=1 fails on any skipped month instead of warning)"
	@echo "  serve        - serve data/site/ locally at http://localhost:8123"
	@echo "  upload-data  - copy the derived report data to the private R2 bucket"
	@echo "                 (DRYRUN=1 to only list what would be copied)"
	@echo "  download-data - copy the derived report data from R2 into data/"
	@echo "  deploy       - publish + deploy-site (manual fallback; CI normally deploys)"
	@echo "  deploy-site  - wrangler deploy of an already-published data/site/"
	@echo "  test         - run the offline synthetic-fixture test scripts"
	@echo "  lint         - run prek (pre-commit) against all files"
	@echo "  clean        - remove data/<YEAR_MONTH> (does not touch other months)"

sync:
	uv sync

focus:
	@if [ -z "$(AWS_PROFILE)" ]; then \
		echo "AWS_PROFILE is not set -- export it or pass AWS_PROFILE=... on the make command line" >&2; \
		exit 1; \
	fi
	FOCUS_BUCKET=$$(op read "op://Engineering/ci-reports-config/FOCUS_BUCKET" --account $(OP_ACCOUNT)) \
	FOCUS_EXTRA_BUCKETS=$$(op read "op://Engineering/ci-reports-config/FOCUS_EXTRA_BUCKETS" --account $(OP_ACCOUNT) 2>/dev/null || true) \
	FOCUS_EXTRA_PROFILES="$(FOCUS_EXTRA_PROFILES)" \
	  uv run python -m ci_reports.focus_extract "$(AWS_PROFILE)" $(YEAR_MONTH)

clickhouse:
	CH_HOST=$$(op read "op://Engineering/ci-reports-config/CH_HOST" --account $(OP_ACCOUNT)) \
	CH_USER=$$(op read "op://Engineering/ci-reports-config/CH_USER" --account $(OP_ACCOUNT)) \
	CH_PASS=$$(op read "op://Engineering/ci-reports-config/CH_PASS" --account $(OP_ACCOUNT)) \
	  uv run python -m ci_reports.clickhouse_extract $(YEAR_MONTH)

ci-metrics:
	CH_HOST=$$(op read "op://Engineering/ci-reports-config/CH_HOST" --account $(OP_ACCOUNT)) \
	CH_USER=$$(op read "op://Engineering/ci-reports-config/CH_USER" --account $(OP_ACCOUNT)) \
	CH_PASS=$$(op read "op://Engineering/ci-reports-config/CH_PASS" --account $(OP_ACCOUNT)) \
	  uv run python -m ci_reports.ci_metrics_extract $(YEAR_MONTH)

ci-metrics-snapshot:
	uv run python -m ci_reports.ci_metrics $(STRICT_FLAG)

render:
	uv run python -m ci_reports.render $(YEAR_MONTH)
	@echo "Wrote data/$(YEAR_MONTH)/report.html"

render-all: snapshot ci-metrics-snapshot
	uv run python -m ci_reports.render --all

report: focus clickhouse render

sheet-import:
	uv run python -m ci_reports.sheet_import \
	  data/ternary/ternary-cost-2024-04-to-2026-07.csv \
	  data/ternary/ternary-runtime-2024-04-to-2026-07.csv

snapshot:
	uv run python -m ci_reports.snapshot $(STRICT_FLAG)

publish: render-all
	uv run python -m ci_reports.publish $(STRICT_FLAG)

serve:
	cd data/site && python3 -m http.server 8123

# deploy-site runs after publish, not as a second prerequisite, so make -j
# can't start the upload before the site is built.
deploy: publish
	@$(MAKE) --no-print-directory deploy-site

deploy-site:
	@if [ ! -x node_modules/.bin/wrangler ]; then \
		echo "Wrangler is not installed -- run npm ci --include=dev --ignore-scripts first" >&2; \
		exit 1; \
	fi
	@if [ -z "$(CLOUDFLARE_ACCOUNT_ID)" ] || [ -z "$(CLOUDFLARE_API_TOKEN)" ]; then \
		echo "CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN must both be exported first" >&2; \
		exit 1; \
	fi
	@tag="$$(git rev-parse --short HEAD)-$$(date -u +%Y%m%d%H%M%S)"; \
	./node_modules/.bin/wrangler deploy --tag "$$tag" --message "ci-reports $$tag"

# The derived inputs the site is built from (focus_totals.json, clickhouse/,
# the two snapshots), plus backup copies of the per-month CSVs and the
# pre-FOCUS sheet CSVs, which exist nowhere else. An allowlist, not a
# denylist, so raw FOCUS exports (focus_raw/), rendered output and stray
# files never leave this machine.
# aws s3 sync matches these against paths relative to data/, and `*` also
# matches `/`.
R2_DATA_FILTERS = --exclude '*' \
	--include '*/financials.csv' \
	--include '*/runtime.csv' \
	--include '*/focus_totals.json' \
	--include '*/clickhouse/*' \
	--include 'ternary/*' \
	--include 'trend_snapshot.json' \
	--include 'ci_metrics_snapshot.json'

# R2 credentials come from the environment when set (GitHub Actions), and
# from `pass` otherwise (the read/write token, under PASS_PREFIX). They're
# mapped to AWS_* variables only inside the recipe. AWS_PROFILE and
# AWS_SESSION_TOKEN are cleared so a user's own AWS session can't mix with
# the R2 keys.
PASS_PREFIX ?= sysadmin/services/cloudflare/pytorch
R2_ENV = \
	: "$${R2_ACCESS_KEY_ID:=$$(pass show $(PASS_PREFIX)/ci_reports_data_rw_access_key_id | head -n1)}"; \
	: "$${R2_SECRET_ACCESS_KEY:=$$(pass show $(PASS_PREFIX)/ci_reports_data_rw_secret_access_key | head -n1)}"; \
	: "$${R2_BUCKET:=$$(pass show $(PASS_PREFIX)/ci_reports_data_bucket | head -n1)}"; \
	: "$${CLOUDFLARE_ACCOUNT_ID:=$$(pass show $(PASS_PREFIX)/account_id | head -n1)}"; \
	if [ -z "$$R2_ACCESS_KEY_ID" ] || [ -z "$$R2_SECRET_ACCESS_KEY" ] || [ -z "$$R2_BUCKET" ] || [ -z "$$CLOUDFLARE_ACCOUNT_ID" ]; then \
		echo "R2 credentials missing: set R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET and CLOUDFLARE_ACCOUNT_ID, or add them to pass under $(PASS_PREFIX)" >&2; \
		exit 1; \
	fi; \
	unset AWS_PROFILE AWS_SESSION_TOKEN; \
	export AWS_ACCESS_KEY_ID="$$R2_ACCESS_KEY_ID" AWS_SECRET_ACCESS_KEY="$$R2_SECRET_ACCESS_KEY"; \
	export AWS_DEFAULT_REGION=auto AWS_REQUEST_CHECKSUM_CALCULATION=when_required AWS_RESPONSE_CHECKSUM_VALIDATION=when_required; \
	R2_ENDPOINT="https://$$CLOUDFLARE_ACCOUNT_ID.r2.cloudflarestorage.com"

# Never --delete: R2 has no object versioning, so a deleted object is gone.
# The snapshots are rebuilt first so a new month is frozen into them before
# upload. CI then reuses those frozen entries instead of recomputing them.
upload-data: snapshot ci-metrics-snapshot
	@$(R2_ENV); \
	aws s3 sync data/ "s3://$$R2_BUCKET/" --endpoint-url "$$R2_ENDPOINT" \
		$(R2_DATA_FILTERS) $(if $(DRYRUN),--dryrun)

download-data:
	@$(R2_ENV); \
	aws s3 sync "s3://$$R2_BUCKET/" data/ --endpoint-url "$$R2_ENDPOINT" \
		$(R2_DATA_FILTERS) --only-show-errors

test:
	uv run python tests/test_focus_extract.py
	uv run python tests/test_amd_cost.py
	uv run python tests/test_sheet_import.py
	uv run python tests/test_architecture_sources.py
	uv run python tests/test_ci_metrics.py
	uv run python tests/test_lf_hosted_exclusion.py
	uv run python tests/test_publish_strict.py
	uv run python tests/test_render_determinism.py

lint:
	prek run --all-files

clean:
	rm -rf data/$(YEAR_MONTH)

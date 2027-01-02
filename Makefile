# ============================================================================
# ArgoCD GitOps Repository Makefile
# ============================================================================
#
# Local helpers for linting, validation, and cluster bootstrap. CI runs the
# authoritative checks (see .gitlab-ci.yml).
#
# Usage:
#   make help              - Show this help
#   make lint-docs         - Lint all markdown files
#   make lint-yaml         - Lint all YAML files
#   make validate          - Lint Markdown and YAML, run the CI script tests
#   make validate-app APP=apps/<tier>/<name>  - Validate one app dir
#   make crds-catalog      - Fetch the CRD schemas validate-app needs
#   make bootstrap         - Apply the app-of-apps bootstrap (argocd/)
#
# ============================================================================

.PHONY: help setup lint lint-docs lint-yaml test validate validate-app crds-catalog \
	new-app scrape-hosts vendor-chart secret-refresh \
	bootstrap bootstrap-repo-secret bootstrap-root status clean
.DEFAULT_GOAL := help

# ============================================================================
# Configuration
# ============================================================================

MARKDOWNLINT_CONFIG := .config/.markdownlint-cli2.jsonc
YAMLLINT_CONFIG := .config/.yamllint
ARGOCD_NAMESPACE := argocd

# Local stand-ins for what ci-base bakes in. The CRD catalog ref and the
# Kubernetes version are read from the sibling ci-components checkout, so local
# runs validate like CI without a second pin.
CI_DOCKERFILE := ../ci-components/.ci/docker/Dockerfile
CRDS_CATALOG_REF := $(shell sed -n 's/^ARG CRDS_CATALOG_REF=//p' $(CI_DOCKERFILE) 2>/dev/null)
KUBECONFORM_KUBERNETES_VERSION ?= $(shell sed -n 's/^ARG KUBERNETES_VERSION=//p' $(CI_DOCKERFILE) 2>/dev/null)
CRDS_CATALOG_DIR ?= $(CURDIR)/.cache/crds-catalog-$(CRDS_CATALOG_REF)
COSIGN_PUB ?= $(CURDIR)/../helm-charts/cosign.pub
export CRDS_CATALOG_DIR COSIGN_PUB KUBECONFORM_KUBERNETES_VERSION

# ============================================================================
# Help
# ============================================================================

help: ## Show this help message
	@echo "ArgoCD GitOps Repository - Available Commands:"
	@echo ""
	@grep -E '^[a-zA-Z0-9_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'
	@echo ""

# ============================================================================
# Setup
# ============================================================================

setup: ## Install pre-commit hooks and development dependencies
	@echo "Installing pre-commit hooks..."
	@pre-commit install
	@pre-commit install --hook-type commit-msg
	@echo "Done. Pre-commit hooks are now active."

# ============================================================================
# Linting
# ============================================================================

lint-docs: ## Lint all markdown files with markdownlint-cli2
	@echo "Linting markdown files..."
	@markdownlint-cli2 --config $(MARKDOWNLINT_CONFIG) "**/*.md" "#node_modules" "#.archive"

lint-yaml: ## Lint all YAML files
	@echo "Linting YAML files..."
	@yamllint -c $(YAMLLINT_CONFIG) .

lint: lint-docs lint-yaml ## Lint Markdown and YAML

test: ## Run the .ci/scripts tests (CI test:ci-scripts)
	@cd .ci/scripts && uv run -q --no-project --with pytest --with pytest-cov --with pyyaml --with requests pytest

validate: lint test ## Lint and script tests (apps: validate-app)
	@echo "✅ Lint and script tests passed"

# ============================================================================
# App validation (mirrors CI validate:apps for a single app dir)
# ============================================================================

validate-app: ## Validate one app: make validate-app APP=apps/<tier>/<name>
	@if [ -z "$(APP)" ]; then \
		echo "❌ Error: APP not set"; \
		echo "Usage: make validate-app APP=apps/<tier>/<name>"; \
		exit 1; \
	fi
	@python3 .ci/scripts/validate_app.py $(APP)

crds-catalog: ## Fetch the CRD schema catalog CI pins (CRDS_CATALOG_REF in ci-components)
	@test -n "$(CRDS_CATALOG_REF)" || { echo "CRDS_CATALOG_REF not found in $(CI_DOCKERFILE)"; exit 1; }
	@test ! -d "$(CRDS_CATALOG_DIR)" || { echo "$(CRDS_CATALOG_DIR) already present"; exit 0; }; \
	  mkdir -p "$(CRDS_CATALOG_DIR).tmp" && \
	  curl -fsSL "https://github.com/datreeio/CRDs-catalog/archive/$(CRDS_CATALOG_REF).tar.gz" \
	    | tar -xz -C "$(CRDS_CATALOG_DIR).tmp" --strip-components=1 && \
	  mv "$(CRDS_CATALOG_DIR).tmp" "$(CRDS_CATALOG_DIR)" && \
	  echo "fetched crds-catalog $(CRDS_CATALOG_REF) into $(CRDS_CATALOG_DIR)"

new-app: ## Create the files of an app for a homelab chart: make new-app NAME=<chart> [TIER=services] [SECRET=1] [VERSION=X.Y.Z] [SERVICE=name:port]
	@test -n "$(NAME)" || { echo "Usage: make new-app NAME=<chart> [TIER=services] [SECRET=1] [VERSION=X.Y.Z] [SERVICE=name:port]"; exit 1; }
	@python3 scripts/new_app.py $(NAME) $(if $(TIER),--tier $(TIER)) $(if $(SECRET),--secret) \
	  $(if $(VERSION),--version $(VERSION)) $(if $(SERVICE),--service $(SERVICE))

scrape-hosts: ## Write the LXC scrape targets from the sibling proxmox-infra checkout [CHECK=1 to compare only]
	@python3 scripts/scrape_hosts.py $(if $(CHECK),--check)

# Runs the Renovate vendoring script for the version pinned in
# $(APP)/kustomization.yaml: it replaces $(APP)/charts/<name>-<version>/ and
# removes the copy of another version, if there is one.
vendor-chart: ## Vendor the pinned chart of a vendored app: make vendor-chart APP=apps/data/postgresql
	@test -n "$(APP)" || { echo "Usage: make vendor-chart APP=apps/data/<name>"; exit 1; }
	@python3 -c 'import sys,yaml; c=yaml.safe_load(open(sys.argv[1]))["helmCharts"][0]; print(c["repo"].removeprefix("oci://"), c["name"], c["version"])' $(APP)/kustomization.yaml \
	  | { read -r repo name version; \
	      old=$$(ls "$(APP)/charts" 2>/dev/null | sed -n "s/^$$name-//p" | grep -vxF "$$version" | head -n 1); \
	      scripts/renovate-vendor-chart.sh "$(APP)" "$$repo/$$name" "$$version" "$${old:-$$version}"; }

# ============================================================================
# Secrets
# ============================================================================

secret-refresh: ## After a Vault change: refresh and restart what uses it: make secret-refresh SECRET=k8s/<ns>/<name> [ARGS=--dry-run]
	@test -n "$(SECRET)" || { echo "Usage: make secret-refresh SECRET=k8s/<namespace>/<secret> [ARGS=--dry-run]"; exit 1; }
	@python3 scripts/secret_refresh.py $(SECRET) $(ARGS)

# ============================================================================
# ArgoCD Bootstrap (app-of-apps: argocd/root.yaml -> argocd/apps-set.yaml)
# ============================================================================

bootstrap: ## Apply the ApplicationSet (argocd/); make bootstrap-root adds the root Application
	@echo "🚀 Bootstrapping the app-of-apps..."
	kubectl apply -k argocd/
	@echo ""
	@echo "✅ ApplicationSet applied (run make bootstrap-root for the root Application)"
	@echo ""
	@echo "Next steps:"
	@echo "1. Get admin password: kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d"
	@echo "2. Port-forward: kubectl port-forward svc/argocd-server -n argocd 8080:443"
	@echo "3. Create Git repository secret (make bootstrap-repo-secret SSH_KEY_PATH=...)"
	@echo "4. Every app auto-syncs; a sync that fails on a missing dependency retries"

bootstrap-repo-secret: ## Create Git repository secret (requires SSH_KEY_PATH env var)
	@if [ -z "$(SSH_KEY_PATH)" ]; then \
		echo "❌ Error: SSH_KEY_PATH environment variable not set"; \
		echo "Usage: make bootstrap-repo-secret SSH_KEY_PATH=~/.ssh/id_ed25519"; \
		exit 1; \
	fi
	@echo "Creating Git repository secret..."
	kubectl create secret generic gitlab-repo-secret \
		-n $(ARGOCD_NAMESPACE) \
		--from-literal=type=git \
		--from-literal=url=ssh://git@source.example.com/example-org/argo-apps.git \
		--from-file=sshPrivateKey=$(SSH_KEY_PATH) \
		--dry-run=client -o yaml | kubectl apply -f -
	kubectl label secret gitlab-repo-secret \
		-n $(ARGOCD_NAMESPACE) \
		argocd.argoproj.io/secret-type=repository --overwrite
	@echo "✅ Git repository secret created"

bootstrap-root: ## Apply only the root ArgoCD Application
	@echo "Applying root ArgoCD Application..."
	kubectl apply -f argocd/root.yaml
	@echo "✅ Root Application created"
	@echo ""
	@echo "Monitor deployment:"
	@echo "  kubectl get applications -n argocd -w"

# ============================================================================
# ArgoCD Operations
# ============================================================================

status: ## Show status of all ArgoCD applications
	@kubectl get applications -n $(ARGOCD_NAMESPACE)

# ============================================================================
# Cleanup
# ============================================================================

clean: ## Remove temporary files
	@echo "Cleaning temporary files..."
	@find . -name ".DS_Store" -delete
	@echo "✅ Cleanup complete"

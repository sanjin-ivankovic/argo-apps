# CI/CD Pipeline

CI runs on **GitLab CI** (`source.example.com`), one `.gitlab-ci.yml` per repo,
executed by a self-hosted GitLab Runner on a dedicated LXC. Each of the seven
homelab repos defines its own native pipeline. **Lint + validate run on every
merge request** (so Renovate/feature MRs get a ✓/✗ commit status), while the
side-effecting jobs — **publish, build, sign, release — only run on `main`**.
CD is ArgoCD: every app auto-syncs, so a merge to `main` is the deploy.

Running CI off-cluster keeps the cluster's RAM and Longhorn storage for
workloads rather than per-run pipeline pods.

## Architecture

```text
GitLab (source.example.com)
      │  push (main) / merge request / schedule
      ▼
GitLab CI pipeline (.gitlab-ci.yml in each repo)
      │  jobs run on the homelab GitLab Runner
      ▼
gitlab-runner LXC (Docker executor, host docker socket)
      │  builds + pushes signed artifacts
      ▼
Harbor (registry.example.com) + cosign signatures
      │
      ▼
Native GitLab commit status (✓ / ✗ on the pipeline)
```

The runner is a dedicated LXC (`gitlab-runner`, in proxmox-infra) using the
**Docker executor bound to the host's Docker socket** — image builds run with
plain `docker build` against that daemon (no kaniko, no privileged DinD). Every
job carries `tags: [docker]` to target this runner. Every argo-apps job, and
most jobs of the other repos, run on the shared `ci-base` image
(`registry.example.com/homelab/ci-components/ci:latest`, unpinned; the runner
pulls it on every job). proxmox-infra builds its own CI image, and a few jobs
elsewhere use an upstream image such as Node, uv or Renovate. `ci-base` bakes
git, gitleaks, cosign, shellcheck, yamllint, markdownlint-cli2, pytest,
python3, nodejs, the Docker CLI, trivy, yq, make, helm, kustomize, kubeconform
with the CRDs-catalog, and the publish/sanitize Python tooling at `/opt/ci`.
Its tool versions are pinned and bumped in `homelab/ci-components`.

GitLab triggers pipelines and reports commit status directly — no external
webhook, event source, or status-API round-trip.

## Pipeline shape (per repo)

Most jobs come from **GitLab CI/CD Components** published by the
`homelab/ci-components` project (the CI/CD Catalog hub). Each repo includes a
component by ref and passes typed `inputs:`:

```yaml
include:
  - component: $CI_SERVER_FQDN/homelab/ci-components/scan-secrets@<version>
```

Every component's `image` input defaults to the consumer's `$CI_IMAGE`
variable, so most includes
need no `image:` line, and
the lint/scan components fall back to config defaults baked into ci-base at
`/opt/ci/config/` when no repo-local `.config/` rule file exists.

argo-apps includes `scan-secrets`, `lint-yaml`, `lint-shell`,
`test-ci-scripts`, `notify-ntfy` and `mirror-github`. argo-apps' own
`validate:apps` and `validate:argocd` stay inline, since they are
repo-specific. Stages run fail-fast, gated by `rules:changes` so
only relevant jobs run; argo-apps' stages are:

```text
scan → lint → validate → mirror
```

- **`scan:secrets`** — gitleaks over full history, every MR + main push,
  unconditional (bypass-proof; catches secrets that slip past local hooks).
- **`lint:*`** — one job per tool (`yaml`, `shell`, each from its
  `lint-*` component), gated to its file types. Each reads the shared
  `.config/` rule files.
- **`test:ci-scripts`** — pytest for the Python scripts (the
  `test-ci-scripts` component), gated to `.ci/scripts/**`.
- **`validate:apps`** + **`validate:argocd`** — argo-apps' inline validation
  (see
  [per-repo validation](#per-repo-validation) below).
- **`diff:apps`** — MRs only: what the MR changes in the cluster, resource by
  resource, for each changed app. The merge request links the report as
  "Rendered changes"; the job log shows the same. It never blocks a merge.
- **`mirror`** — `mirror:github` (the `mirror-github` component) publishes on
  the scheduled pipeline (see [Scheduled jobs](#scheduled-jobs)). On an MR it
  runs the same sanitization checks and pushes nothing.

### Per-repo validation

<!-- markdownlint-disable MD013 -->

| Repo | Validation / build jobs |
| --- | --- |
| `argo-apps` | `validate:apps` — per changed app dir: `kustomize build --enable-helm \| kubeconform` against the baked CRDs-catalog (no cluster) |
| `helm-charts` | `validate:charts` (helm lint → dep update → template), `validate:standard`, `scan:charts`; `publish:charts` (helm push → cosign sign → `crane delete` rollback) + ntfy notify |
| `proxmox-infra` | `lint:tofu`, `validate:tofu`, `lint:ansible`, `lint:python`, `lint:komodo`, `lint:host-ips`, `test:*`; `build:<image>` ×3 (pihole, unbound, dnscrypt-proxy), `sign:<image>` for pihole and unbound; `deploy:*` verifies their signatures first; `plan:tofu`, and `apply:tofu` by hand |
| `ci-components` | its own components, the `ci-base` build, scan and signature, `release:gitlab` |
| `renovate` | `validate:renovate-config`, `test:scripts` |
| `mcp-plugins` | `lint:manifests`, `lint:plugin`, `test:python`, `scan:deps` |
| `portfolio-site` | `lint:js`, `lint:diagrams`, `build:site`; `deploy:site` on `main` |

<!-- markdownlint-enable MD013 -->

## Branch / event gating

A `workflow:rules` block at the top of each `.gitlab-ci.yml` dedupes pipelines:
**merge-request pipelines on branches, push pipelines only on `main`**.
Side-effecting jobs (publish, image build, sign,
release) carry main-push (or tag) rules, while read-only lint/validate/scan jobs
run on MRs too so a Renovate/feature MR gets a commit status before merge.

`rules:changes` then narrows each job to the files it cares about — a docs-only
MR runs `scan:secrets` and skips the rest (markdownlint runs in
pre-commit); an app-manifest MR runs `validate:apps`; a
`charts/*/Chart.yaml` bump on main runs `publish:charts`. The pipeline
graph shows exactly which checks ran.

pre-commit is **not** run in CI — it stays a local-only developer hook.
Markdown style and commit-message grammar are checked only there. The checks
that guard the cluster run as the CI jobs above, and `scan:secrets` runs
server-side unconditionally (local hooks can be bypassed with `--no-verify`,
web-UI edits, or Renovate commits).

## Scheduled jobs

Recurring work runs as **GitLab pipeline schedules**, defined in ci-components
`.ci/schedules.yaml`. A job picks its schedule by name
(`$CI_PIPELINE_SCHEDULE_DESCRIPTION`), and `check:schedules` compares the file
with GitLab every night. This repo has one schedule, "GitHub mirror"; the
`homelab/ci-components` README lists all of them.

- **Renovate** — centralized in the **`homelab/renovate`** project: a single
  schedule (daily 05:00, 06:00 and 07:00, Europe/Berlin) runs the upstream
  `renovate-bot/renovate-runner` template with
  `--autodiscover=true --autodiscover-filter=homelab/*`. Every repo carries
  only a `renovate.json` extending the shared preset
  (`local>homelab/renovate`); there are **no per-repo Renovate schedules or
  jobs**. Tokens come from Vault (`kv/ci/renovate`); the engine image and
  runner template ref are pinned (Renovate-tracked) in the `homelab/renovate`
  repo itself.
- **Renovate lanes** — every path is in the auto lane (soak 1/3/7 days,
  Renovate merges everything below major) unless `renovate.json` lists it in
  `lane-core`: argocd, cert-manager, external-secrets, longhorn, metallb,
  traefik, authentik, cloudflared, postgresql, valkey and harbor, where every
  update is a manual merge. Harbor charts carry no soak: Harbor publishes
  no release dates, and helm-charts soaked the image before it published
  the chart. Every app deploys as soon as its pin merges, so the lane is
  the only gate. The lane table and what each MR label means are in the
  `homelab/renovate` README.
- **GitHub mirror** — one schedule per mirrored repo (argo-apps 04:00,
  helm-charts 04:10, proxmox-infra 04:20, ci-components 04:30,
  renovate 04:50, mcp-plugins 05:00 Europe/Berlin), named
  "GitHub mirror", which the `mirror:github` job matches.
- **Image rebuild** — none here: this repo builds no image. OS-package
  fixes enter ci-base through ci-components' weekly "CI image rebuild"
  schedule (`apk upgrade`).

### GitHub mirror flow

```text
mirror:github job (mirror-github component, /opt/ci tooling from ci-base)
  -> python3 /opt/ci/publish_github.py --verbose
       sanitize_repo.py     copies the git-tracked files; rewrites every
                            text file (anything not a known binary and
                            without a NUL byte) per sanitize-config.yaml
       verify_sanitization.py   HARD GATE: every file and path in the
                                output is scanned for every replacement
                                key and verification term
       gitleaks dir         HARD GATE: credential scan of the output
                            with this repo's .config/.gitleaks.toml
       git push --force github main
         (HTTPS, x-access-token:${GITHUB_TOKEN}@github.com/owner/repo)
```

The three Python scripts (`publish_github.py`, `sanitize_repo.py`,
`verify_sanitization.py`) live in `homelab/ci-components` and are baked into the
shared `ci-base` image at `/opt/ci/`. Every repo's `mirror:github` job (the
`mirror-github` component) runs them straight from `/opt/ci/` at runtime, so the
tooling is defined once and inherited by each thin per-repo CI image — there is
no per-repo copy and no sync step. Each repo keeps only its own
`.ci/sanitize/sanitize-config.yaml`, which the baked scripts read via the
`SOURCE_REPO` they operate on.

#### Token + sanitization config

The GitHub token (Vault `kv/ci/github`, field `publish_token`, read by the
component) is a fine-grained PAT with
contents:write on the target GitHub repos only; `publish_github.py` redacts it
from every logged URL. `<repo>/.ci/sanitize/sanitize-config.yaml` is layered:
it `extends` the shared base baked into ci-base at
`/opt/ci/config/sanitize-base.yaml` (common domain/name/path replacements,
exclusions, and verification terms) and adds only repo-specific entries. The
merge is union-only for the protective lists — a child config can add
exclusions and sensitive terms but never remove one from the base. The
flattened replacements (longest-first) are applied to every text file;
`exclude_patterns`/`exclude_dirs` drop secrets and caches;
`verification.additional_sensitive_terms` lists PAT prefixes the verifier
refuses to publish if found.

## Cosign signing

Every custom OCI artifact pushed to Harbor (CI images, Helm charts, the
proxmox-infra images) is cosign-signed immediately after upload, by digest:

```bash
cosign login "$HARBOR_HOST" -u "$HARBOR_USERNAME" --password-stdin
cosign signing-config create \
  --no-default-fulcio --no-default-rekor --no-default-tsa --no-default-oidc \
  --out /tmp/signing-config.json
VAULT_TOKEN=$(printf '%s' "$VAULT_ID_TOKEN" \
  | vault write -field=token auth/jwt/login role=ci-cosign jwt=-)
cosign sign --yes --signing-config=/tmp/signing-config.json \
  --new-bundle-format --key hashivault://cosign "<ref>@<digest>"
```

The empty signing-config (no Fulcio/Rekor/TSA/OIDC) is the cosign-v3 way to
sign **without** a public-Rekor transparency-log entry: the cluster/runner
can't reach `rekor.sigstore.dev`, and for a private Harbor signed with a static
keypair the public log is meaningless — provenance is the key, verified
offline.

The key is the Vault Transit key `cosign` (ECDSA P-256, not exportable): the
job logs in with its `id_tokens` JWT as role `ci-cosign`, which may only sign
with that key and only from a protected branch, and Vault does the signing,
so the private key never reaches a job. The public half is committed at
`helm-charts/cosign.pub` (and baked into ci-base at
`/opt/ci/config/cosign.pub`) for verification with `--rekor-threshold=0`, the
verify-side counterpart of not uploading a tlog entry. `validate:apps` verifies
every homelab chart an app pins against it, and proxmox-infra's deploy jobs
verify the images they deploy; an artifact without a signature from this key
fails both.

## Secrets

Harbor auth comes from the **GitLab Harbor integration** on the `homelab`
group, which injects `$HARBOR_USERNAME` / `$HARBOR_PASSWORD` / `$HARBOR_HOST` /
`$HARBOR_URL` / `$HARBOR_OCI` / `$HARBOR_PROJECT` into every project's CI/CD.
Every other secret comes from Vault (`kv/ci/<name>`, signing through Transit),
except the ntfy pair, which are CI/CD variables:

<!-- markdownlint-disable MD013 -->

| Variable | Scope | Used by |
| --- | --- | --- |
| `NTFY_URL` (plain) + `NTFY_TOKEN` | group | `notify-ntfy` failure alerts and the helm-charts publish notify, topic `ci`; the token is the ntfy `gitlab` user's (write-only), protected so MR pipelines skip; kept out of Vault so alerts still fire while it is sealed |

<!-- markdownlint-enable MD013 -->

CI needs no dedicated registry/clone secrets of its own: Harbor auth comes from
the group integration, GitLab clones natively via `CI_JOB_TOKEN`, and commit
status is native.

## Per-app validate (argo-apps)

`validate:apps` is gated on `rules:changes` (native): `apps/**` and the two
scripts below. When it runs,
[`detect_apps.py`](../.ci/scripts/detect_apps.py) enumerates the changed app
dirs (a dynamic set native `rules` can't list), and the job loops
[`validate_app.py`](../.ci/scripts/validate_app.py) over each. In an MR
pipeline the range starts at the MR's merge base, so every commit in the MR
counts; on main it starts at the previous main commit. When neither base is
reachable, or one of the two scripts changed, every app is validated.
`validate:argocd` runs the same check on `argocd/` (the ApplicationSet) when
that directory changes:

```text
kustomize build --enable-helm <dir> | kubeconform -strict -summary \
  -schema-location default -schema-location /opt/crds-catalog/... \
  -skip CustomResourceDefinition
```

kubeconform validates against the **datreeio CRDs-catalog baked into the CI
image** at `/opt/crds-catalog` — no cluster access needed. CRDs the catalog
doesn't cover are skipped per `validate_app.py`.

## Verifying a chart signature locally

<!-- markdownlint-disable MD013 -->

```bash
# <version>: the pin in apps/user/searxng/kustomization.yaml
cosign verify --key ../helm-charts/cosign.pub --rekor-threshold=0 \
  registry.example.com/example-org/helm-charts/searxng:<version>
```

<!-- markdownlint-enable MD013 -->

## Status

| Layer | Source of truth | Notes |
| --- | --- | --- |
| ArgoCD | GitLab (`main`) | All Applications + the `apps` ApplicationSet |
| GitLab CI | GitLab | One `.gitlab-ci.yml` per repo; native status |
| GitLab Runner | proxmox-infra | `gitlab-runner` LXC, Docker-socket executor |
| Harbor | Self-hosted | Registry + cosign signatures |

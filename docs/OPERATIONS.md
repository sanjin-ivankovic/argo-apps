# Operations

Day-2 runbook for the platform: how to sync, validate, inspect, and rotate
the things you touch routinely. For symptom-based debugging (sync stuck,
ingress 404, login loop, cert not issuing), see
[TROUBLESHOOTING.md](TROUBLESHOOTING.md).

## Table of Contents

- [Sync Model](#sync-model)
- [Deploying a Change](#deploying-a-change)
- [Inspecting State](#inspecting-state)
- [Validating Before Commit](#validating-before-commit)
- [Secret Rotation](#secret-rotation)
- [Authentik Break-Glass Login](#authentik-break-glass-login)
- [Routine Checks](#routine-checks)
  - [Alerts](#alerts)
- [Workload Balance](#workload-balance)

## Sync Model

Every app auto-syncs with prune and selfHeal: a merge to `main` is the
deploy. An app opts out with `autoSync: false` in its `config.yaml`. The
gate for the core apps is the merge: Renovate's `core` lane labels their
updates `manual-merge` and never automerges them.

`main` takes changes only through a merge request: nobody can push to it,
and a merge needs a green pipeline, so `validate:apps` runs before anything
reaches ArgoCD. ArgoCD reconciles against `main`. A new `apps/*/*/config.yaml`
needs no ApplicationSet sync: its Git files generator creates the Application
on its next poll of `main`.

## Deploying a Change

```bash
# 1. Validate locally (see Validating Before Commit)
make validate-app APP=apps/<tier>/<app>

# 2. Commit on a branch, push it and open an MR; merge once its pipeline is green
git switch -c feat/<app>-<change>
git add apps/<tier>/<app>/
git commit -m "feat(<app>): <change>"
git push -u origin HEAD

# 3. The merge deploys: watch the automated sync converge
argocd app wait <app>
```

A new app's Application appears once the ApplicationSet has polled `main`
(about 3 minutes after the merge) and syncs on its own.

## Inspecting State

```bash
# All generated Applications and their sync/health status
kubectl get applications -n argocd

# The ApplicationSet that generates them
kubectl get applicationsets -n argocd

# Detail for one app (sync status, last error, revision)
argocd app get <app>
kubectl describe application <app> -n argocd
```

## Validating Before Commit

```bash
# Which apps changed (used by CI fan-out)
python3 .ci/scripts/detect_apps.py

# Full validate for one app: kustomize build -> kubeconform
make validate-app APP=apps/<tier>/<app>

# Render only, no schema validation
kubectl kustomize apps/<tier>/<app>

# ApplicationSet / bootstrap changes
kubectl kustomize argocd

# Lint and secret-scan changed files
pre-commit run --files <changed-files>
```

The sanitize tooling lives in `homelab/ci-components` (baked into ci-base at
`/opt/ci/`), not in this repo. To prove a change is mirror-safe before the
nightly run, run its three gates from a ci-components checkout. The config
extends a file that exists only in ci-base, so work on a copy of it:

```bash
out=$(mktemp -d)
sed "s#/opt/ci/config/#$PWD/.ci/config/#" \
  ../argo-apps/.ci/sanitize/sanitize-config.yaml > "$out/config.yaml"
python3 .ci/scripts/sanitize_repo.py ../argo-apps \
  --output "$out/tree" --config "$out/config.yaml"
python3 .ci/scripts/verify_sanitization.py --public "$out/tree" \
  --config "$out/config.yaml"
gitleaks dir "$out/tree" --redact --config ../argo-apps/.config/.gitleaks.toml
```

## Secret Rotation

Secret values live in HashiCorp Vault, `kv/k8s/<namespace>/<secret>`; each
app's `ExternalSecret` in `apps/<tier>/<app>/secrets/` names the path (see
[SECURITY.md](SECURITY.md#adding-a-secret)). Rotation changes Vault only, no
commit:

```bash
vault login -method=userpass
# Write the new value from stdin, never as an argument
vault kv patch -mount=kv k8s/<namespace>/<secret> <field>=-

# Refresh the ExternalSecrets that read it and restart their workloads.
# Lists them and asks first; ARGS=--dry-run only lists.
make secret-refresh SECRET=k8s/<namespace>/<secret>
```

Without the second step ESO refreshes the Secret within its
`refreshInterval` (1h), but pods read env only when they start.

A value shared by several apps (a database password in
`kv/k8s/postgresql/<app>-db-secret`, the Valkey password) is read from that
one entry by every consumer, so one write updates all of them. Two apps hold
their own copy inside a stored connection URL, which needs the new password
as well: OneTimeSecret (`REDIS_URL` in
`kv/k8s/onetimesecret/onetimesecret-secret`) and DocuSeal (`DATABASE_URL` in
`kv/k8s/docuseal/docuseal-secret`). The PostgreSQL databases hook creates
roles but never changes an existing role's password: rotate the role in
PostgreSQL as well.

## Authentik Break-Glass Login

The break-glass admin is `akadmin` on <https://auth.example.com>. Its password
is the field `AUTHENTIK_BOOTSTRAP_PASSWORD` in Vault
`kv/k8s/authentik/authentik-secret`; no pod or Kubernetes Secret holds it.

Authentik reads `AUTHENTIK_BOOTSTRAP_PASSWORD` and `AUTHENTIK_BOOTSTRAP_TOKEN`
only on the first start against an empty database. For a new install without a
database restore, add both keys to
`apps/infra/authentik/secrets/authentik-external-secret.yaml` and to
`global.env` in its `values.yaml` before the first sync, and remove them
after the first login.

## Routine Checks

```bash
# Edge: pods, routes, certificates
kubectl get pods -n traefik
kubectl get ingressroute -A
kubectl get certificates -A

# Data: stateful pods and volumes
kubectl get pods -n postgresql
kubectl get pods -n valkey
kubectl get pvc -A
```

### Alerts

Alertmanager (`apps/infra/kube-prometheus-stack/`) sends every firing and
resolved alert to the ntfy topic `alerts` through the `ntfy-alertmanager`
bridge in the same namespace. `Watchdog` and `InfoInhibitor` go to the
`null` receiver. When alerts stop arriving, check the chain in order:

```bash
kubectl -n monitoring get pods
kubectl -n monitoring logs deploy/ntfy-alertmanager
kubectl -n ntfy logs deploy/ntfy | grep -i alertmanager
```

An outage of this chain itself, or of the Proxmox host under it, is reported
by Gatus on Unraid (`http://10.130.0.30:8085`) through an ntfy of its own,
`http://10.130.0.30:8086`, topic `outages`. `GatusDown` and `UnraidNtfyDown`
cover the other direction.

Log shipping: `LogShipperDown` (Alloy on an LXC stopped),
`LogShipperPushFailing` (Loki keeps answering 5xx, so that shipper's queue
is stalled) and `LogShipperDroppingEntries`. Storage and TLS:
`LonghornVolumeDegraded` / `LonghornVolumeFaulted`, `LonghornDiskFilling`
(over 70%) / `LonghornDiskNotSchedulable`, `CertificateExpiringSoon`
(cert-manager renewal failing for two weeks) and `CertificateNotReady`.

Host alerts (`HostExporterDown`, `HostRootDisk*`, `HostMemoryLow`,
`HostSystemdUnitFailed`, `HostContainerRestarting`) cover the Proxmox LXCs.
`GitLabRunnerNotPolling` means the runner container is gone, hung or cut off
from GitLab: no pipeline runs, and no pipeline can report it.
`EtcdBackupStale` means the nightly Semaphore task "Talos: etcd Backup"
failed or did not run; `EtcdBackupMetricMissing` means node_exporter or the
`etcd-backup-age` timer on semaphore stopped, or the backup playbook did not
write its metrics. `TalosUpgradePending` and `KubernetesUpgradePending` mean
the nodes have run another version than proxmox-infra pins for three days: a
merged version MR still needs its upgrade run. `HostBackupStale` means a
backup a host job writes itself (bitwarden's nightly dump and R2 upload) has
no completed run in 26 h; `HostBackupMetricMissing` means the `backup-age`
timer on that host stopped. `HostSystemdUnitFailed` also covers the weekly
`docker-prune` timer on the Docker hosts.

Security updates on `semaphore` and `vault`, the two hosts outside the weekly
patching: `HostSecurityUpdatesPending` (an update has waited three days),
`HostSecurityUpdatesUnknown` (the package lists or the metrics are not
refreshed) and `HostRebootRequired`. Reboot by hand: `semaphore` when no task
is running, `vault` when you can unseal it afterwards.

Placement: `WorkersUnbalanced` (requested memory differs by more than 20
points between workers for 36 h, so the nightly descheduler runs did not
level them) and `CoreDNSReplicasOnOneNode` (both CoreDNS replicas on one
node for 26 h). See [Workload Balance](#workload-balance).

Data and Secrets: `DatabaseBackupStale` (a PostgreSQL or Valkey backup
CronJob has not succeeded in 26 h), `RestoreTestStale` (a weekly restore test
has not succeeded in 8 days), `SecretStoreNotReady` (External Secrets cannot
use Vault) and `ExternalSecretNotReady` (one ExternalSecret fails while Vault
works).

ArgoCD: `ArgoAppUnhealthy` (an app not Healthy or Progressing for 15 min),
`ArgoAppSyncFailed` (a sync ended Error or Failed) and `ArgoAutoSyncStuck`
(an app OutOfSync for 30 min: the automated sync did not converge).

Firing alerts and silences: <https://alertmanager.example.com> (LAN only).
Scrape targets: <https://prometheus.example.com/targets>. etcd is scraped on
2383 with the `etcd-client-cert` client certificate (CN=prometheus, issued
from the Talos etcd CA, valid until 2036-11-01).

## Workload Balance

The scheduler places a pod once, on the worker with the most unrequested
CPU and memory; nothing moves it afterwards. Two CronJobs in
`apps/infra/descheduler/` repair placement every night (details in
[INFRASTRUCTURE.md](INFRASTRUCTURE.md#descheduler)):

- `descheduler`, 04:00-04:45: moves pods off the worker whose requested
  memory sits more than 5 points above the worker mean, while another sits
  5 below it.
- `descheduler-system`, 04:50: splits CoreDNS replicas that share a node.

Both work on resource requests, so every container sets cpu and memory
requests; `validate:apps` fails on one that does not.

After a rolling upgrade or reboot of the workers, check the uncordon and
level the workers at once instead of waiting for 04:00:

```bash
kubectl get nodes   # no SchedulingDisabled left
job=after-drain-$(date +%s)
kubectl -n descheduler create job --from=cronjob/descheduler "$job"
kubectl -n descheduler wait --for=condition=complete "job/$job" --timeout=5m
kubectl -n descheduler logs "job/$job" | grep -E 'classified|Evicted'
```

After a control-plane reboot, check CoreDNS:

```bash
kubectl -n kube-system get pods -l k8s-app=kube-dns -o wide
kubectl -n kube-system rollout restart deploy/coredns   # if both share a node
```

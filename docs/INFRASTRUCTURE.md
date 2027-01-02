# Infrastructure

This document provides comprehensive documentation for all infrastructure
components that power the platform.

## Table of Contents

- [Overview](#overview)
- [Infrastructure Components](#infrastructure-components)
- [Component Details](#component-details)
- [External Services](#external-services)
- [Maintenance](#maintenance)

## Overview

The platform's infrastructure components carry sync-wave values that record
their dependency order. The waves do not order the sync; retry does (see
[ARCHITECTURE.md](ARCHITECTURE.md#sync-waves-and-retry)).

**Waves**:

- **Wave -1**: Priority Classes (foundational scheduling)
- **Wave 0**: ArgoCD, cert-manager, External Secrets (core platform)
- **Wave 1**: MetalLB, Longhorn, Metrics Server (networking, storage, metrics)
- **Wave 2**: Traefik (ingress controller)
- **Wave 3**: Authentik, Cloudflare DDNS, Cloudflared, Descheduler,
  External Services

**Location**: `apps/infra/` (infrastructure manifests, one dir per component)

**Management**: Each component ships an `apps/infra/<component>/config.yaml`.
The single ApplicationSet at
[argocd/apps-set.yaml](../argocd/apps-set.yaml) (git files generator,
`path: apps/*/*/config.yaml`) generates one ArgoCD Application per component
from that file — there are no hand-written per-component Application manifests.

## Infrastructure Components

<!-- markdownlint-disable MD013 MD060 -->
| Component             | Namespace         | Source            | Wave | Priority            |
| --------------------- | ----------------- | ----------------- | --------- | ------------------------- |
| **Priority Classes**  | Cluster-wide      | Raw manifests     | -1        | N/A                       |
| **ArgoCD**            | `argocd`          | Kustomize         | 0         | `critical-infrastructure` |
| **cert-manager**      | `cert-manager`    | Jetstack Helm     | 0         | `critical-infrastructure` |
| **External Secrets**  | `external-secrets`| ESO Helm          | 0         | `critical-infrastructure` |
| **MetalLB**           | `metallb-system`  | MetalLB Helm      | 1         | `critical-infrastructure` |
| **Traefik**           | `traefik`         | Traefik Helm      | 2         | `critical-infrastructure` |
| **Longhorn**          | `longhorn-system` | Longhorn Helm     | 1         | `high-priority-stateful`  |
| **Metrics Server**    | `kube-system`     | Metrics Server    | 1         | `critical-infrastructure` |
| **External Services** | `traefik`         | Raw manifests     | 3         | N/A                       |
| **Cloudflare DDNS**   | `cloudflare-ddns` | Custom OCI        | 3         | `normal-priority`         |
| **Cloudflared**       | `cloudflared`     | Custom OCI        | 3         | `normal-priority`         |
| **Authentik**         | `authentik`       | Authentik Helm    | 3        | `high-priority-stateful`  |
| **Descheduler**       | `descheduler`     | kubernetes-sigs Helm | 3      | `critical-infrastructure` |
| **kube-prometheus-stack** | `monitoring`  | prometheus-community Helm | 3 | `critical-infrastructure` |
| **Loki**              | `monitoring`      | Grafana Helm      | 3         | `high-priority-stateful`  |
| **Alloy**             | `monitoring`      | Grafana Helm      | 3         | `critical-infrastructure` |
<!-- markdownlint-enable MD013 MD060 -->

---

## Component Details

### Priority Classes

**Description**: Three-tier priority class system for pod scheduling, plus
the cluster-level RBAC that belongs to no other app

**Location**: `apps/infra/priority-classes/`

**Sync Wave**: -1 (must exist before pods are scheduled)

**Classes**:

<!-- markdownlint-disable MD013 MD060 -->
| Class                     | Value         | Global Default | Use Case                |
| ------------------------- | ------------- | -------------- | ----------------------- |
| `critical-infrastructure` | 1,000,000,000 | No             | Traefik, ArgoCD, etc.   |
| `high-priority-stateful`  | 100,000,000   | No             | Databases, caches       |
| `normal-priority`         | 0             | **Yes**        | Stateless applications  |
<!-- markdownlint-enable MD013 MD060 -->

**Eviction Order**: Under resource pressure, normal-priority pods evicted
first, then high-priority-stateful, critical-infrastructure never evicted.

**Resources**:

- `critical-infrastructure.yaml`
- `high-priority-stateful.yaml`
- `normal-priority.yaml`
- `node-reader.yaml` (RBAC: nodes may list all Node objects)
- `mcp-reader.yaml` (read-only identity of the homelab MCP servers)

---

### ArgoCD

**Description**: GitOps continuous delivery platform

**Location**: `apps/infra/argocd/`

**Namespace**: `argocd`

**Sync Wave**: 0

**Priority Class**: `critical-infrastructure`

**Components**:

- `argocd-server` - Web UI and API
- `argocd-repo-server` - Git repository interface
- `argocd-application-controller` - Reconciliation loop
- `argocd-redis` - Cache for application state

**Features**:

- Self-managing via GitOps after bootstrap
- UI: `https://argo.example.com`
- Auto-sync for every app
- Git polling: Every 3 minutes
- ApplicationSet for automatic app discovery

**High Availability**: 1 replica (sufficient for homelab)

**Storage**: Persistent volume for repository cache

---

### cert-manager

**Description**: Automated TLS certificate management

**Location**: `apps/infra/cert-manager/`

**Namespace**: `cert-manager`

**Chart**: Jetstack cert-manager with CRDs
(version pinned in the app kustomization)

**Sync Wave**: 0

**Priority Class**: `critical-infrastructure`

**Components**:

- `cert-manager-controller` - Certificate lifecycle management
- `cert-manager-webhook` - Validating webhook for CRDs
- `cert-manager-cainjector` - CA bundle injection

**ClusterIssuers**:

- `letsencrypt-prod` - Production Let's Encrypt

**Challenge Method**: DNS01 via Cloudflare

**Wildcard Certificate**: `*.example.com` (renews after two thirds of its
lifetime)

**Configuration**:

- DNS01 recursive nameservers: `1.1.1.1`, `1.0.0.1`
- Cloudflare API token: ExternalSecret `cloudflare-api`, from Vault
  `kv/k8s/cert-manager/cloudflare-api`
- Node affinity: Infrastructure tier
- Tolerations: Control-plane taints

See [SECURITY.md](SECURITY.md#tls-certificates) for details.

---

### External Secrets

**Description**: External Secrets Operator; builds every app Secret from
HashiCorp Vault

**Location**: `apps/infra/external-secrets/`

**Namespace**: `external-secrets`

**Source**: External Secrets Helm chart (version pinned in the app
kustomization)

**Sync Wave**: 0

**Priority Class**: `critical-infrastructure`

**How It Works**: each app's `ExternalSecret` names a Vault path under
`kv/k8s/`; ESO reads it through the ClusterSecretStore `vault` (Vault
`kubernetes` auth, role `eso`) and writes the Secret it owns.

See [SECURITY.md](SECURITY.md#external-secrets-and-hashicorp-vault) for
details.

---

### MetalLB

**Description**: Bare metal load balancer (L2 mode)

**Location**: `apps/infra/metallb/`

**Namespace**: `metallb-system`

**Chart**: `https://metallb.github.io/metallb`
(version pinned in the app kustomization)

**Sync Wave**: 1

**Priority Class**: `critical-infrastructure`

**Mode**: Layer 2 (ARP)

**IP Pool Configuration**:

```text
apiVersion: metallb.io/v1beta1
kind: IPAddressPool
metadata:
  name: default
  namespace: metallb-system
spec:
  addresses:
    - 10.140.0.60-10.140.0.70
```

The pool is the `.60`–`.70` block that proxmox-infra `docs/NETWORK.md`
reserves on `40_SERVER`. Two addresses are pinned below; the rest are free
for new LoadBalancer Services.

**L2Advertisement**: Announces IPs via ARP on local network

**Assigned IPs** (pinned with the `metallb.io/loadBalancerIPs` annotation,
for PostgreSQL with `loadBalancerIP` in its chart values):

<!-- markdownlint-disable MD013 -->
| IP | Services | Purpose |
| --- | --- | --- |
| 10.140.0.60 | `traefik/traefik-lan` (443, 80), `traefik/gitlab-ssh-lan` (22) | LAN: `lan`/`lan-http`, GitLab SSH; every LAN DNS name points here; shared via `metallb.io/allow-shared-ip: lan-shared-ip` |
| 10.140.0.65 | `postgresql/postgresql` (5432) | Shared PostgreSQL |
<!-- markdownlint-enable MD013 -->

**Components**:

- `metallb-controller` - IP allocation
- `metallb-speaker` - ARP announcement (DaemonSet)

---

### Traefik

**Description**: Cloud-native edge router and Kubernetes Ingress controller

**Location**: `apps/infra/traefik/`

**Namespace**: `traefik`

**Chart**: Traefik Helm chart (official)

**Sync Wave**: 2

**Priority Class**: `critical-infrastructure`

**Features**:

- HTTP/HTTPS ingress
- IngressRoute CRD (Traefik-native, NOT standard Kubernetes Ingress)
- TLS termination
- ForwardAuth middleware (Authentik integration)
- Let's Encrypt integration via cert-manager
- Automatic HTTP → HTTPS redirect

**EntryPoints**:

<!-- markdownlint-disable MD013 -->
| Entrypoint | Port | Exposed on | Serves |
| --- | --- | --- | --- |
| `lan` | 443 (container 8443) | `traefik-lan` (10.140.0.60) | Every app, ungated |
| `lan-http` | 80 (container 8080) | `traefik-lan` (10.140.0.60) | Redirect to `lan` |
| `public` | 443 (container 9443) | `traefik` (ClusterIP only) | Public routes (tunnel origin), gated where needed |
| `public-http` | 80 (container 9080) | `traefik` (ClusterIP only) | Redirect to `public` |
<!-- markdownlint-enable MD013 -->

Each port opts into one Service through the chart's per-port `expose` map, so
the `lan` entrypoint is never reachable through the tunnel. Every app has a
`lan` route; public apps add a `public` route for the same host. See
[Exposure Model](SECURITY.md#exposure-model).

**Services**: `traefik-lan` is a `LoadBalancer` on the MetalLB address every
LAN name resolves to; `traefik`, the public Service, is a plain `ClusterIP`
that only the Cloudflare tunnel reaches. The API port 9000 is never exposed.

**Certificates**: one wildcard certificate (`example.com`, `*.example.com`)
served by the default `TLSStore` on every TLS entrypoint

**Middleware**:

- `chain-no-auth` (rate limit + security headers) - applied to `public` and
  `lan` at entrypoint level
- `authentik-forwardauth` (in the `authentik` namespace) - SSO authentication
  via Authentik's embedded outpost, on the four gated public hosts

**Important**: Use `IngressRoute` CRD, not `kind: Ingress` (standard K8s
resource).

---

### Longhorn

**Description**: Cloud-native distributed block storage for Kubernetes

**Location**: `apps/infra/longhorn/`

**Namespace**: `longhorn-system`

**Chart**: `https://charts.longhorn.io`
(version pinned in the app kustomization)

**Sync Wave**: 1

**Priority Class**: `high-priority-stateful`

**Features**:

- Distributed replicated storage
- Snapshots and backups
- Storage class provider
- Web UI for management

**Storage Classes**:

- `longhorn` - Default storage class (2 replicas). The PostgreSQL and Valkey
  volumes run with 3, set on the Longhorn volume itself; set it again if one of
  them is recreated

**UI**: `https://longhorn.example.com` (LAN-only on the `lan` entrypoint, no
login — Longhorn has no auth of its own, so it must never be routed through
`public` or the tunnel)

**Backup Target**: External S3-compatible store (configure your own target
if you need backups)

**Snapshots**: `daily-snapshot` (`base/recurringjob.yaml`) runs at 22:30 UTC
and keeps three per volume, on the same disks as the data: a way back after a
bad update, not a backup. To go back, park the app in Git (`replicaCount: 0`),
attach the volume in maintenance mode in the UI, revert, detach, and unpark.
Only the Prometheus volume is left out, through these labels on its PVC:
`recurring-job.longhorn.io/source` and
`recurring-job-group.longhorn.io/no-snapshots`, both `enabled`.

**Components**:

- `longhorn-manager` - Storage orchestration (DaemonSet)
- `longhorn-driver` - CSI driver
- `longhorn-ui` - Web interface

**Node Requirements**:

- Talos node image with the `siderolabs/iscsi-tools` extension
- `iscsi_tcp` kernel module loaded (Talos machine config)

**Troubleshooting**: See [Longhorn volumes stuck attaching][lh-attach] in
TROUBLESHOOTING.md.

[lh-attach]: TROUBLESHOOTING.md#longhorn-volumes-stuck-attaching-on-every-node

---

### External Services

**Description**: Proxying external services (non-Kubernetes apps) via Traefik

**Location**: `apps/infra/external-services/`

**Namespace**: `traefik`

**Sync Wave**: 3

**Purpose**: Route hosts that run outside the cluster (Proxmox LXCs, Unraid)
through Traefik with the shared wildcard certificate. "External" means
off-cluster backend, not internet-facing: only `translate`, `plex` and `seerr`
also have a `public` route.

**Pattern**: selectorless headless Service → EndpointSlice (backend IP:port)
→ IngressRoute

**Services Proxied** (IngressRoute manifests in
`apps/infra/external-services/ingress-routes/`):

<!-- markdownlint-disable MD013 MD060 -->
| Manifest | Hosts |
| --- | --- |
| **bitwarden** | `bitwarden.example.com`, `smtp4dev.example.com` |
| **gitlab** | `source.example.com` (SSH: `gitlab-ssh-lan` on 10.140.0.60) |
| **gatus** | `gatus.example.com` (Unraid; `http://10.130.0.30:8085` in an outage) |
| **immich** | `immich.example.com` |
| **komodo** | `komodo.example.com` |
| **libretranslate** | `translate.example.com` (public, ForwardAuth), `translate.example.com` (LAN, ungated) |
| **nextcloud** | `nextcloud.example.com` |
| **paperless-ngx** | `paperless.example.com` |
| **pihole** | `pihole1.example.com`, `pihole2.example.com`, `pihole3.example.com` (Unraid) |
| **semaphore** | `semaphore.example.com` |
| **servarr** | `bazarr`, `lingarr`, `notifiarr`, `prowlarr`, `qbit`, `radarr`, `sonarr`, `tautulli` (LAN only); `plex`, `seerr` (LAN + public) |
| **technitium** | `dns1.example.com`, `dns2.example.com` |
| **unraid** | `unraid.example.com` |
| **zerobyte** | `zerobyte.example.com` |
<!-- markdownlint-enable MD013 MD060 -->

**Example Configuration** (Unraid,
`apps/infra/external-services/`):

```text
# Service (selectorless, headless)
apiVersion: v1
kind: Service
metadata:
  name: unraid
  namespace: traefik
spec:
  clusterIP: None
  ports:
    - port: 80
      targetPort: 80
      name: http
      protocol: TCP

# EndpointSlice (backend IP mapping)
apiVersion: discovery.k8s.io/v1
kind: EndpointSlice
metadata:
  name: unraid
  namespace: traefik
  labels:
    kubernetes.io/service-name: unraid
addressType: IPv4
endpoints:
  - addresses:
      - 10.130.0.30
    conditions:
      ready: true
ports:
  - port: 80
    name: http
    protocol: TCP

# IngressRoute
apiVersion: traefik.io/v1alpha1
kind: IngressRoute
metadata:
  name: unraid-ingressroute
  namespace: traefik
spec:
  entryPoints:
    - lan
  routes:
    - kind: Rule
      match: Host(`unraid.example.com`)
      services:
        - kind: Service
          name: unraid
          port: 80
```

---

### Cloudflare DDNS

**Description**: Keeps Cloudflare DNS records pointed at the current public
IP (replaces the UniFi OS built-in DDNS client)

**Location**: `apps/infra/cloudflare-ddns/`

**Namespace**: `cloudflare-ddns`

**Chart**: `oci://registry.example.com/example-org/helm-charts/cloudflare-ddns`
(version pinned in the app kustomization)

**Sync Wave**: 3

**Priority Class**: `normal-priority`

**Credentials**: Cloudflare API token via ExternalSecret, from Vault
`kv/k8s/cloudflare-ddns/cloudflare-ddns-api`

---

### Cloudflared

**Description**: Cloudflare Tunnel for secure external access without
exposing ports

**Location**: `apps/infra/cloudflared/`

**Namespace**: `cloudflared`

**Chart**: `oci://registry.example.com/example-org/helm-charts/cloudflared`
(version pinned in the app kustomization)

**Sync Wave**: 3

**Priority Class**: `normal-priority`

**Purpose**: Create secure tunnel from Cloudflare edge to cluster

**Configuration**:

- Tunnel token: ExternalSecret, from Vault
  `kv/k8s/cloudflared/cloudflared-tunnel-token`
- Tunnel name: `homelab-k8s`
- Ingress rules route each public hostname → Traefik `public`
  (ClusterIP); the `lan` entrypoint is not an origin

**Features**:

- No inbound firewall holes
- DDoS protection via Cloudflare
- Automatic TLS termination
- Zero Trust access policies

**Publicly exposed apps**: Only hostnames added as tunnel **public hostnames**
(in the Cloudflare Zero Trust dashboard) are reachable externally, and only
through their `public` route; LAN-only apps have no public DNS and no tunnel
route. Each public hostname points at Traefik's `public`, so the gated
per-app IngressRoute (and any SSO middleware) applies. The full list with gates
is in [SECURITY.md](SECURITY.md#what-the-tunnel-actually-publishes); highlights:

- `privatebin.example.com` — Authentik SSO (PrivateBin has no auth of its own)
- `gist.example.com` — Authentik SSO **in addition to** OpenGist's built-in
  login on the tunnel; the `lan` route for the same host keeps the built-in
  login alone.
- `auth.example.com` — the Authentik portal itself; it must stay published so
  the login redirects of gated tunnel hosts can complete externally.

**Credentials**: ExternalSecret `cloudflared-tunnel-token`, from Vault
`kv/k8s/cloudflared/cloudflared-tunnel-token`

---

### Authentik

**Description**: SSO portal, Traefik ForwardAuth provider (embedded
outpost), **and OIDC provider** — the single identity component for the
platform. Every ForwardAuth-gated route runs on Authentik, and
Stirling-PDF and Semaphore authenticate against its OIDC clients.

**Location**: `apps/infra/authentik/`

**Namespace**: `authentik`

**Chart**: `https://charts.goauthentik.io/authentik`
(version pinned in the app kustomization)

**Sync Wave**: 3 — Authentik depends on PostgreSQL (wave 4), so on a cold
bootstrap it crash-loops until the database is up, then recovers on its own.
The inversion is intentional; the infra band caps at 3.

**Priority Class**: `high-priority-stateful`

**Workloads**: `authentik-server` (portal, API, embedded outpost) and
`authentik-worker` (background tasks, blueprint application) Deployments.

**UI**: `https://auth.example.com` — Traefik IngressRoute → Service
`authentik-server` port 80 → container 9000, wildcard `*.example.com` cert
from the default TLSStore. The portal route carries **no** auth middleware:
Authentik is the auth source, so gating it is a login loop.

**Features**:

- Single ForwardAuth middleware (`authentik-forwardauth`) backed by the
  embedded outpost at `/outpost.goauthentik.io/auth/traefik`
- Per-app proxy providers in `forward_single` mode; access control is a
  per-application `admins` group binding — a host with no application gets
  a 404 from the outpost (fails closed), a user outside `admins` is denied
- Declarative blueprints for providers, applications, bindings, and the
  outpost assignment; flows, users, and MFA enrolment are UI-managed

**Database**: `authentik` database on the shared PostgreSQL cluster, created
by the postgresql app's database hook (`databases:` in its values).
PostgreSQL is the **only** backend — Authentik uses no Redis/Valkey.

**Credentials**: ExternalSecrets in `apps/infra/authentik/secrets/`, from
Vault `kv/k8s/authentik/<secret>`:

- `authentik-secret` — `AUTHENTIK_SECRET_KEY` (**immutable**: cookie signing
  and unique IDs) and `AUTHENTIK_POSTGRESQL__PASSWORD` (read from the
  postgresql entry `kv/k8s/postgresql/authentik-db-secret`). The `akadmin`
  login is Vault only, see
  [OPERATIONS.md](OPERATIONS.md#authentik-break-glass-login)
- `authentik-oidc-clients` — plaintext OIDC client secrets (single source of
  truth), read by the blueprints via `!Env` from the worker environment

**Notifications**: No SMTP relay in the cluster — password recovery links
are minted in the Admin UI (user → *View recovery link*).

**Blueprints (config-as-code)**: `apps/infra/authentik/blueprints/*.yaml`,
mounted into the worker via the `authentik-blueprints` ConfigMap (kustomize
`configMapGenerator`, chart value `blueprints.configMaps`):

- `00-groups.yaml` — group `admins`
- `10-proxy-providers.yaml` — forward-auth proxy providers (PrivateBin,
  LibreTranslate, DocuSeal, OpenGist) with their applications and
  admins-only bindings
- `20-oauth2-providers.yaml` — OIDC providers (Stirling-PDF, Semaphore,
  SilverBullet) + scope mappings
- `30-outpost.yaml` — embedded outpost provider assignment

**Traefik Middleware**:

```text
apiVersion: traefik.io/v1alpha1
kind: Middleware
metadata:
  name: authentik-forwardauth
  namespace: authentik
spec:
  forwardAuth:
    address: http://authentik-server.authentik.svc.cluster.local/outpost.goauthentik.io/auth/traefik
    trustForwardHeader: true
    maxResponseBodySize: 1048576
    authResponseHeaders:
      - X-authentik-username
      - X-authentik-groups
      - X-authentik-email
      - X-authentik-name
      - X-authentik-uid
```

**Chart caveat**: chart versions track authentik releases (`YYYY.M.patch`)
and the values contract moves between minors (2025.10 removed Redis
entirely). Pin the exact version and re-render before accepting a Renovate
bump.

#### Validating an Authentik config change before syncing

There is no offline config validator. `kustomize build apps/infra/authentik
--enable-helm` proves the manifests render; whether Authentik accepts a
blueprint only shows up **after sync**, on the blueprint instance status:
Admin UI → Customization → Blueprints (or the worker logs). A failed
blueprint shows "error" on the instance — the pods do not crash. On the
first parallel apply, instances can transiently show "error" from cross-file
ordering; re-applying clears it.

---

### kube-prometheus-stack

**Description**: Prometheus, Alertmanager and Grafana with the
prometheus-operator, kube-state-metrics and node-exporter on every node

**Location**: `apps/infra/kube-prometheus-stack/`

**Namespace**: `monitoring` (labelled `privileged` for node-exporter's
host access)

**Chart**: `https://prometheus-community.github.io/helm-charts`
`kube-prometheus-stack` (version pinned in the app kustomization). The
CRDs exceed the client-side apply limit, so the app sets
`serverSideApply: true`.

**Sync Wave**: 3

**Priority Class**: `critical-infrastructure` (Grafana `normal-priority`)

**Storage**: Prometheus 50Gi (30 days, capped at 42GB), Alertmanager 1Gi;
both Longhorn. To grow the Prometheus volume, patch its PVC first, then
change `values.yaml`: a StatefulSet never resizes its PVCs.

**Scrape targets on Talos**:

- etcd on the control-plane IPs, port 2383, client mTLS with
  `etcd-client-cert` (CN=prometheus, issued from the Talos etcd CA)
- kube-controller-manager (10257) and kube-scheduler (10259): bound to
  `0.0.0.0` by proxmox-infra `ansible/talos/patches/controlplane.yaml`
- kube-proxy is off until the next `upgrade-k8s` renders its
  `metricsBindAddress`
- ServiceMonitors, PodMonitors, Probes, ScrapeConfigs and PrometheusRules
  from every namespace
- Infra and services apps: Traefik (per-router labels), ArgoCD, Longhorn,
  cert-manager, MetalLB (behind kube-rbac-proxy, Prometheus' ServiceAccount
  is granted read), External Secrets, Authentik (server and worker), Harbor
  (core, registry, jobservice and harbor-exporter), Loki and Alloy

**Proxmox LXC hosts**: `base/scrapeconfig-hosts.yaml` scrapes the LXCs
(`lxc-node` on 9100, `lxc-cadvisor` on 9338, `instance` = host name). The
agents come from proxmox-infra's `monitoring_agent` role; the Core-zone
hosts need its `monitoring_exporters` UniFi rule. `make scrape-hosts` writes
the target lists from proxmox-infra's `ansible/inventory/hosts.snapshot.json`
(sibling checkout; `CHECK=1` only compares). `HostNotMonitored` fires when
Proxmox has a `docker` LXC that is not in them.
`base/prometheusrule-hosts.yaml` alerts on unreachable agents, low root
disk and memory, failed systemd units, restarting containers and a stale
Talos etcd backup (more than 26h, from the semaphore textfile metric), and
on nodes that run another Talos or Kubernetes version than the pinned one.
`base/gatus.yaml` scrapes Gatus on Unraid and alerts when it or its ntfy is
down.
`base/prometheusrule-data.yaml` alerts on stale database backups and on
ExternalSecrets or the Vault store not Ready.
The Node Exporter Full dashboard (`dashboards/`) covers these hosts.

**Proxmox host**: `base/pve-exporter.yaml` reads the PVE API on pve
(10.105.0.4:8006) with the read-only token `pve-exporter@pve!prometheus`
(PVEAuditor on `/`) and reports the node, storage and every guest. Alerts:
`PveExporterDown`, `PveGuestNotRunning` (start-on-boot guests only) and
`PveStorageFull`.

`base/pve-disk-exporter.yaml` reads the SMART state, the wear and the ZFS pool
`rpool` from the same API with the same token. Alerts: `PveZfsPoolUnhealthy`,
`PveZfsDeviceErrors`, `PveDiskUnhealthy`, `PveDiskWornOut` (under 20% of the
rated life left) and `PveDiskExporterDown`. The pool stripes two SSDs without
a mirror, so losing one loses the pool; recovery is from PBS.

**ArgoCD**: `base/prometheusrule-argocd.yaml` alerts on an app that is not
Healthy for 15 minutes, a failed sync, and an app OutOfSync for 30
minutes, from the `argocd_app_info` and `argocd_app_sync_total` metrics.

**Cloudflare tunnel**: `base/cloudflared.yaml` scrapes the cloudflared pod
and alerts when the tunnel has had no connection for 5 minutes
(`CloudflareTunnelDown`).

**Alerting**: Alertmanager webhook to `ntfy-alertmanager`
(`base/ntfy-alertmanager.yaml`), which publishes to ntfy topic `alerts` as
user `alertmanager`

**Routes**: `grafana.example.com`, `prometheus.example.com`,
`alertmanager.example.com` on `lan` only. Prometheus and Alertmanager have
no login; Grafana uses `grafana-admin`.

**Credentials**: ExternalSecrets, from Vault `kv/k8s/monitoring/<secret>`:
`grafana-admin`, `etcd-client-cert`, `ntfy-alertmanager-token`,
`pve-exporter` (also feeds the Secret `pve-disk-exporter`)

---

### Loki

**Description**: Log store, single binary on the filesystem. Grafana's
`Loki` datasource (kube-prometheus-stack values) queries it.

**Location**: `apps/infra/loki/`

**Namespace**: `monitoring` (created by kube-prometheus-stack; sync that
first)

**Chart**: `https://grafana.github.io/helm-charts` `loki` (version pinned in
the app kustomization). The kustomization declares
`monitoring.coreos.com/v1/ServiceMonitor` in `apiVersions`, or the offline
render drops the chart's ServiceMonitor.

**Sync Wave**: 3

**Priority Class**: `high-priority-stateful`

**Storage**: 30Gi Longhorn, 30-day retention enforced by the compactor

**Inputs**: Alloy in the cluster pushes to the `loki` Service; the Proxmox
LXCs push to `https://loki.example.com/loki/api/v1/push` on `lan`. That route
serves the push path only and needs basic auth (user `alloy`). Loki itself
runs with `auth_enabled: false`.

**Credentials**: ExternalSecret `loki-push-auth` from Vault
`kv/k8s/monitoring/loki-push-auth` (the htpasswd line, stored as rendered)

---

### Descheduler

**Description**: CronJob that levels the three workers. The scheduler only
places a pod once; after a drain, an upgrade or a new app the workers drift
apart and nothing moves pods back. The descheduler evicts pods from the
worker whose requested memory sits more than 5 points above the worker
mean, when another worker sits more than 5 points below it, and the
scheduler re-places them. Only memory is balanced: upstream counts a worker
as underutilised only when it is below the mean on every listed resource,
so with CPU listed too, a worker short on memory but level on CPU never
qualifies. It works on resource requests, the same numbers the scheduler
uses, so a container without requests is invisible to it.

**Location**: `apps/infra/descheduler/`

**Namespace**: `descheduler`

**Chart**: `https://kubernetes-sigs.github.io/descheduler/` `descheduler`
(version pinned in the app kustomization)

**Sync Wave**: 3

**Priority Class**: `critical-infrastructure`

**Window**: four runs, 04:00-04:45 Europe/Berlin, at most 5 evictions per
node per run. Pods with Longhorn volumes are moved too (a restart of 30-90 s
while the volume reattaches). Never evicted: `kube-system`,
`longhorn-system`, `metallb-system`, `postgresql`, `traefik`, `valkey`.

**Plugins**: `LowNodeUtilization` (deviation thresholds), `RemoveDuplicates`,
`RemovePodsViolatingTopologySpreadConstraint` (hard and soft constraints).

**Second release** `descheduler-system` (`values-system.yaml`), 04:50: only
`RemoveDuplicates` in `kube-system`, on every node including the control
planes. CoreDNS has two replicas with preferred anti-affinity only, so a
drained control plane can leave both on one node, and a reboot of that node
then stops cluster DNS. Static and DaemonSet pods stay protected; the
system-critical protection is off so CoreDNS can move.

**Operations**:

```bash
# Rebalance now instead of waiting for 04:00 (evicts for real)
kubectl -n descheduler create job --from=cronjob/descheduler manual-$(date +%s)
kubectl -n descheduler logs job/<name> | grep -E 'classified|Evicted'
```

`--dry-run` is not a usable preview in the CronJob: in dry-run mode the
first cycle runs on an empty copy of the cluster (upstream sandbox client,
v0.37.0) and a CronJob pod runs only one cycle. Preview a policy change
locally with the same image, `--dry-run=true --descheduling-interval=30s`,
and read the second cycle.

### Alloy

**Description**: DaemonSet on every node, control planes included, that
tails the node's pod log files and pushes them to Loki
(`apps/infra/loki`). Labels: `namespace`, `pod`, `container`, `app`,
`node`, plus `cluster=talos` and `job=kubernetes-pods`.

**Location**: `apps/infra/alloy/`

**Namespace**: `monitoring`

**Chart**: `https://grafana.github.io/helm-charts` `alloy` (version pinned in
the app kustomization)

**Sync Wave**: 3 (after Loki)

**Priority Class**: `critical-infrastructure`

**Host access**: reads `/var/log/pods` read-only and keeps its read
positions in `/var/lib/alloy` on the node, so a restart resumes instead of
re-shipping. Talos writes pod logs `root:root 0640`, so the container runs
as root with every capability dropped and a read-only root filesystem.

**Talos machine logs** (release `alloy-talos`, `values-talos.yaml`): a
second DaemonSet on the host network receives each node's service logs
(machined, apid, kubelet, etcd, containerd; `job=talos-service`, labels
`service`, `level`) on `127.0.0.1:6050` and its kernel log
(`job=talos-kernel`, labels `facility`, `level`) on `127.0.0.1:6051`.
Every node sends to itself, so `node` is the receiving pod's node. The
senders are `machine.logging` and `KmsgLogConfig` in proxmox-infra
`ansible/talos/patches/common.yaml.j2`. `otelcol.receiver.tcplog` is
experimental, which is why this runs apart from the pod-log DaemonSet.

---

## External Services Overview

See [External Services](#external-services) in Component Details above for
the full list.

**Purpose**: Serve every homelab service — in-cluster or not — through the
same Traefik, wildcard certificate and two-tier naming
(`<app>.example.com`, public only where a `public` route exists).

**Benefits**:

- ✅ Single wildcard certificate
- ✅ Centralized access logs
- ✅ Public routes gated at the edge (Cloudflare Access, Authentik ForwardAuth)
- ✅ No inbound port exposure (Cloudflare Tunnel)

---

## Maintenance

### Upgrading Infrastructure Components

**Process**:

1. **Update chart version** in
   `apps/infra/<component>/kustomization.yaml`
2. **Update values** in `apps/infra/<component>/values.yaml`
   if needed
3. **Test locally**:

   ```bash
   kubectl apply -k apps/infra/<component> --dry-run=server
   ```

4. **Commit on a branch and merge through an MR** (`main` takes no direct
   pushes):

   ```bash
   git switch -c chore/<component>-vX.Y.Z
   git add apps/infra/<component>/
   git commit -m "chore(<component>): upgrade to vX.Y.Z"
   git push -u origin HEAD
   ```

5. **The merge deploys**: the app auto-syncs; watch it in the ArgoCD UI

---

### Adding New Infrastructure Component

Infrastructure components follow the **same unified contract** as every other
app: a directory under `apps/infra/` plus a `config.yaml`. There are no
hand-written ArgoCD `Application` manifests to maintain — the ApplicationSet
generates the Application from `config.yaml`.

**Step 1**: Create directory structure

```bash
mkdir -p apps/infra/mycomponent
```

**Step 2**: Create the component configuration in
`apps/infra/mycomponent/` (Helm `kustomization.yaml` + `values.yaml`, or raw
manifests — same as any app).

**Step 3**: Create `apps/infra/mycomponent/config.yaml` declaring the
Application metadata the ApplicationSet consumes:

```text
---
# Application metadata consumed by argocd/apps-set.yaml (git files generator).
namespace: mycomponent   # omit → cluster-scoped (e.g. priority-classes)
syncWave: "3"            # infra band is -1..3 (see ARCHITECTURE.md)
createNamespace: true    # adds CreateNamespace=true syncOption
# serverSideApply: true  # adds ServerSideApply=true syncOption
# autoSync: false        # opts out of automated{prune,selfHeal}
# ignoreDifferences: [...] # raw passthrough block
```

**Without `config.yaml` the ApplicationSet will not generate an Application**,
so the component will neither sync nor be pruned.

**Step 4**: Test locally

```bash
kubectl apply -k apps/infra/mycomponent --dry-run=server
```

**Step 5**: Commit, push, then refresh the `apps` ApplicationSet and sync the
new `mycomponent` Application in ArgoCD.

---

### Backup and Disaster Recovery

**GitOps Benefits**:

- ✅ **Git is the backup** - All configuration in version control
- ✅ **Declarative recovery** - Re-apply `argocd/` (root Application +
  ApplicationSet) to rebuild the entire platform
- ✅ **State versioning** - Git history = infrastructure change log

**Secret Values**: Git holds only `ExternalSecret` references; the values
live in Vault. See [BACKUP-DR.md](BACKUP-DR.md#secret-values-in-vault).

**Persistent Data Backup**:

- PostgreSQL: nightly `pg_dumpall` CronJob to the `postgresql-backups` PVC
  (retention 7; see [BACKUP-DR.md](BACKUP-DR.md))
- Valkey: nightly RDB snapshot to `valkey-primary-backups` (retention 7)
- Longhorn volumes: three daily snapshots inside the cluster, no off-cluster
  backup. PBS backs up the worker VMs whole every night

---

## Related Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) - GitOps patterns and sync waves
- [SECURITY.md](SECURITY.md) - TLS, SSO, secrets management
- [APPLICATIONS.md](APPLICATIONS.md) - User-facing applications
- [CI-CD-PIPELINE.md](CI-CD-PIPELINE.md) - Validation pipeline
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) - Common issues
- [argocd/README.md](../argocd/README.md) -
  Bootstrap process

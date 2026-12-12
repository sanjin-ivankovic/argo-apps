# Rancher

## Purpose

Rancher Manager as the web UI for this cluster: workloads, events, logs,
shells and resource views that kubectl, the ArgoCD UI and Grafana do not
give in one place. It manages only the local cluster; no downstream
clusters are imported or provisioned.

## Deployment

- Path: `apps/services/rancher/`
- Namespace: `cattle-system`
- Sync wave: `"5"` (services tier, manual sync)
- Chart: upstream `rancher` from
  `https://releases.rancher.com/server-charts/stable`, version pinned in
  `kustomization.yaml`
- Route: `https://rancher.example.com` on the `lan` entrypoint only, no
  ForwardAuth. Rancher's local login is the only gate and its admin is
  cluster-admin, so the host never gets a `public` route.
- One replica, TLS terminated by Traefik (`tls: external`), no chart
  Ingress or Gateway (`networkExposure.type: none`).

## Dependencies

- Traefik (`lan` entrypoint) and the wildcard certificate.
- DNS: `rancher` in the proxmox-infra Technitium host list
  (`ansible/configs/technitium.yml`).
- No database, no PVC, no ExternalSecret. State lives in the cluster as
  Rancher CRDs.

## Operations

- **First login**: Rancher generates a bootstrap password into the
  `bootstrap-secret` Secret at first start. Read it once and set the admin
  password at `https://rancher.example.com`:

  ```bash
  kubectl -n cattle-system get secret bootstrap-secret \
    -o go-template='{{.data.bootstrapPassword|base64decode}}{{"\n"}}'
  ```

- **Outside Git**: at runtime Rancher installs its CRDs, the
  `rancher-webhook` admission webhooks, Fleet (`cattle-fleet-system`,
  `cattle-fleet-local-system`), Turtles (`cattle-turtles-system`) and
  `cattle.io` annotations on namespaces and nodes. ArgoCD does not track
  any of it. Auth providers and users are configured in the Rancher UI.
- **Kubernetes minor upgrades**: the chart's `kubeVersion` caps the minor
  (2.16.x accepts `< 1.38`). Before a Talos Kubernetes minor upgrade, check
  that the pinned chart, or a newer one, accepts the target minor. On an
  unsupported minor the chart refuses to render and this app cannot sync.
- **Resource requests**: sized from the November 2026 estimate. Resize from
  the 7-day p95 after the first week (`argocd-application-lifecycle`).
- **Removal**: deleting `config.yaml` removes only what Git rendered. The
  chart's post-delete hook is off (ApplicationSet Applications lack the
  post-delete finalizer). Take an etcd snapshot first, run Rancher's
  upstream cleanup for the runtime objects above, and delete leftovers by
  name, never by a `cattle` selector: Longhorn's own webhooks carry
  `cattle.io` keys. Webhook configurations left with a dead backend and
  `failurePolicy: Fail` block API writes.

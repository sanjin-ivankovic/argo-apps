# Contributing to ArgoCD Homelab

Thank you for your interest in contributing! This project is a portfolio
demonstration of GitOps best practices and infrastructure-as-code principles.
While it's primarily a personal project, I welcome contributions that improve
documentation, fix bugs, or enhance the overall quality.

## Table of Contents

- [Code of Conduct](#code-of-conduct)
- [How Can I Contribute?](#how-can-i-contribute)
- [Development Setup](#development-setup)
- [Contribution Workflow](#contribution-workflow)
- [Style Guidelines](#style-guidelines)
- [Commit Message Conventions](#commit-message-conventions)

## Code of Conduct

This project follows a simple principle: **Be respectful and constructive**.
We're all here to learn and improve.

## How Can I Contribute?

### Reporting Issues

If you find a bug, documentation error, or have a suggestion:

1. **Check existing issues** to avoid duplicates
2. **Create a new issue** with:
   - Clear, descriptive title
   - Detailed description of the problem or suggestion
   - Steps to reproduce (for bugs)
   - Expected vs actual behavior
   - Environment details (if applicable)

### Suggesting Enhancements

Enhancement suggestions are welcome! Please provide:

- **Use case**: Why this enhancement would be useful
- **Proposed solution**: How you envision it working
- **Alternatives**: Any alternative approaches you've considered

### Merge Requests

I welcome merge requests for:

- Documentation improvements
- Bug fixes
- Architecture enhancements
- New application examples
- Workflow improvements

## Development Setup

### Prerequisites

- Kubernetes cluster (local or remote)
- `kubectl` configured
- `helm` v4.x
- `kustomize` v5.x
- ArgoCD CLI (optional but recommended)
- `vault` CLI (to write secret values)

### Local Environment

```bash
# Clone the repository
git clone ssh://git@source.example.com/example-org/argo-apps.git
cd argo-apps

# Once: install the pre-commit hooks
make setup

# Once: fetch the CRD schemas CI validates against
make crds-catalog

# Render one app (kustomize --enable-helm) and validate it, as CI does
make validate-app APP=apps/<tier>/<app>
```

## Contribution Workflow

The repo lives on GitLab. The GitHub copy is a sanitized mirror that is
overwritten every night, so changes go in as GitLab merge requests.

1. **Create a feature branch**

   ```bash
   git checkout -b feat/short-description
   ```

2. **Make your changes**
   - Follow existing patterns and conventions
   - Update documentation if needed
   - Test your changes locally

3. **Validate your changes**

   ```bash
   make validate-app APP=apps/<tier>/<app>
   ```

4. **Commit with meaningful messages** (see [Commit
   Conventions](#commit-message-conventions))

5. **Push the branch**

   ```bash
   git push origin feat/short-description
   ```

6. **Open a merge request** (a merge to `main` deploys)
   - Reference any related issues
   - Describe what changed and why
   - Include before/after examples if applicable

## Style Guidelines

### Kubernetes Manifests

- **Use `kustomization.yaml`** for all deployments
- **Follow naming conventions** documented in
  [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#naming-conventions)
- **Namespace = Directory name** (except for infrastructure components)
- **Secrets**: an `ExternalSecret` referencing HashiCorp Vault, never a
  plaintext `Secret` manifest
- **Labels**: Include standard labels (`app.kubernetes.io/name`,
  `app.kubernetes.io/component`, etc.)

### Helm Charts

- Reference existing charts from the OCI registry when possible
- Use `values.yaml` for configuration
- Document all values with comments

### Directory Structure

```text
apps/<tier>/<app>/        # tier: infra, data, services, user
├── config.yaml           # Required: without it no Application is generated
├── kustomization.yaml    # Required
├── values.yaml           # For Helm deployments
├── ingress/              # Traefik IngressRoute
│   └── ingressroute.yaml
└── secrets/              # ExternalSecrets
    └── <app>-external-secret.yaml
```

### Documentation

- Use Markdown for all documentation
- Include code examples where helpful
- Update the main README if adding significant features
- Keep lines within 80 characters (code blocks are exempt)
- Use proper headings hierarchy

## Commit Message Conventions

Follow conventional commit format:

```text
<type>(<scope>): <subject>

<body>

<footer>
```

The scope is the app or area, for example `searxng`, `traefik` or `docs`.

### Types

- `feat`: New feature
- `fix`: Bug fix
- `docs`: Documentation changes
- `refactor`: Code refactoring
- `chore`: Maintenance tasks
- `test`: Testing improvements
- `ci`: CI pipeline and scripts
- `build`: Build system and images

### Examples

```text
feat(apps): add affine collaborative editor

- Add Affine application with custom Helm chart
- Configure ingress route with TLS
- Add ExternalSecret for database credentials

Closes #123
```

```text
docs(README): update app count to 11

Remove references to archived joplin and transcribe apps.
Update badges and application table.
```

```text
fix(traefik): correct middleware reference in ingress

The middleware namespace was incorrect, causing 404 errors.
Updated to use proper cross-namespace reference.
```

## Testing Requirements

Before opening a merge request:

1. **Validate all manifests**

   ```bash
   make validate-app APP=apps/<tier>/<app>
   ```

2. **Test in a local cluster** (if possible)
   - Kind, k3s, or Minikube recommended
   - Verify the application deploys successfully
   - Check logs for errors

3. **Update documentation** if you changed:
   - Application structure
   - Deployment workflow
   - Prerequisites

## Questions?

Feel free to:

- Open a GitLab issue for discussion
- Check existing documentation in the [docs/](docs/) folder

## License

By contributing, you agree that your contributions will be licensed under the
MIT License.

---

Thank you for helping improve this project!

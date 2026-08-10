# ollama-mcp-images

GitHub-hosted source for two container images that plug an **existing MySQL
database** into local **Ollama** (Qwen3-Coder on a Tesla V100) as an MCP tool
for text-to-SQL. GitHub Actions **autobuilds and pushes to GHCR** on every push
and tag, and weekly for base-image security refresh.

| Image | Purpose | GHCR |
|-------|---------|------|
| `mysql-mcp` | MySQL MCP **server** over SSE/HTTP | `ghcr.io/<owner>/mysql-mcp` |
| `ollmcp` | interactive MCP **client** (ollmcp TUI) | `ghcr.io/<owner>/ollmcp` |

```
        llm.network (podman)
┌───────────────────────────────────────────────┐
│  ollama:11434  ◄── Ollama API ──┐              │
│  ollmcp (interactive TUI) ──────┤              │
│                                 │ SSE/HTTP     │
│                                 └─► mysql-mcp:8000/sse
│                                          │ TCP 3306
└──────────────────────────────────────────┼──────┘
                                            ▼
                          EXISTING remote MySQL (EMS data)
```

## Repo layout

```
ollama-mcp-images/
├── .github/
│   ├── workflows/build-push.yml   # CI: build BOTH images -> GHCR (matrix)
│   └── dependabot.yml             # auto-bump actions + base images
├── mysql-mcp/
│   ├── Containerfile              # SSE MySQL MCP server image
│   └── entrypoint.sh              # validates env, sets allowed hosts, execs
├── ollmcp/
│   └── Containerfile              # interactive ollmcp client image
├── deploy/                        # runtime artifacts for your ucore-hci host
│   ├── mysql-mcp.container        # Quadlet (pulls ghcr.io/<owner>/mysql-mcp)
│   ├── mysql-mcp.env.example      # remote DB creds/target (copy -> 0600)
│   ├── servers.json               # ollmcp -> mysql-mcp SSE endpoint
│   └── ollmcp-run.sh              # launch the interactive client from GHCR
├── .gitignore
├── LICENSE
└── README.md
```

## 1) Create the repo & push

```bash
git init && git add . && git commit -m "initial: ollama MCP images + CI"
git branch -M main
git remote add origin https://github.com/<owner>/ollama-mcp-images.git
git push -u origin main
```

The push triggers `build-and-push`, producing (per image):
`:latest`, `:<app_version>` (e.g. `0.4.4`), `:sha-<gitsha>`, and — when you push
a `vX.Y.Z` git tag — `:X.Y.Z` and `:X.Y`.

## 2) One-time GHCR settings

- **Actions permissions:** the workflow already requests `packages: write` via
  `GITHUB_TOKEN`; no PAT needed. (Repo → Settings → Actions → Workflow
  permissions → ensure "Read and write" is allowed.)
- **Make packages pullable by your host:** after the first successful run, open
  each package (github.com/users/<owner>/packages) → *Package settings* → set
  visibility (Public, or Private + a pull token on the host).
- **Private pull on the host** (only if the package is Private):
  ```bash
  echo "$GHCR_PULL_PAT" | sudo podman login ghcr.io -u <owner> --password-stdin
  ```

## 3) Deploy on your ucore-hci host

```bash
# a) Remote DB creds (mode 0600, root) — point at your EXISTING MySQL server
sudo mkdir -p /srv/podman/config/mysql-mcp
sudo install -o root -g root -m 0600 deploy/mysql-mcp.env.example \
  /srv/podman/config/mysql-mcp/mysql-mcp.env
sudo $EDITOR /srv/podman/config/mysql-mcp/mysql-mcp.env   # host/user/pass/db

# b) Quadlet — set your GHCR owner, then install
sudo cp deploy/mysql-mcp.container /etc/containers/systemd/
sudo sed -i "s#<owner>#your-gh-user#g" /etc/containers/systemd/mysql-mcp.container
sudo systemctl daemon-reload
sudo systemctl start mysql-mcp.service

# c) ollmcp client config + launch
sudo mkdir -p /srv/podman/config/ollmcp
sudo cp deploy/servers.json /srv/podman/config/ollmcp/servers.json
OWNER=your-gh-user ./deploy/ollmcp-run.sh
```

## Version pins

App versions are pinned in the workflow **matrix** (`app_version`) and passed as
build-args, so a rebuild always installs the exact release:

| Component | Where to bump | Default |
|-----------|---------------|---------|
| `mysql-mcp-server` | `.github/workflows/build-push.yml` → matrix `app_version` | `0.4.4` |
| `ollmcp` | same file, other matrix leg | `0.33.2` |

Base image + GitHub Actions are bumped automatically by Dependabot.

## Proxy note (why CI needs none)

Your ucore-hci host egresses through squid, which caused the earlier Ollama
`0.0.0.0` and Open WebUI `503` issues. **GitHub runners have direct internet**,
so the CI build needs no proxy args — pip reaches PyPI natively. The proxy
discipline lives only in the *runtime* artifacts (`deploy/*`): the DB TCP
connection and intra-stack calls bypass squid via `no_proxy`.

## Remote MySQL specifics

- Ensure the host can reach the remote `3306`:
  `timeout 5 bash -c 'echo > /dev/tcp/<db-host>/3306' && echo reachable`
- Grant the read-only user for **your host's source IP**, not `localhost`.
- Prefer `MYSQL_SSL_MODE=REQUIRED` for the remote hop.
- If the DB host is **external/public**, add it (and its subnet) to the
  `no_proxy` lines in `deploy/mysql-mcp.container`.

## Security

- Read-only DB account (`SELECT` only) as a hard backstop.
- Keep ollmcp's Human-in-the-Loop (HIL) on to approve each SQL statement.
- Drop `PublishPort=8000:8000` from the Quadlet to keep mysql-mcp private to
  `llm.network` once you're done debugging.

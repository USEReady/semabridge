# SemaBridge demo on Azure (portal, from GitHub)

A low-cost demo of the `feature/migration_advisor` branch on Azure Container Apps, built from
GitHub on every push and open only to people in the company (Microsoft Entra sign-in).

- **Cost:** about $5/month (container registry). The app scales to zero when unused; Container Apps'
  monthly free grant covers about 100 hours of use at this size.
- **Trade-off:** data lives inside the container and resets to the shipped demo data whenever the
  app restarts or wakes up. The first visit after a quiet spell takes 30–60 seconds.

## Settings used below

| Setting | Value |
|---|---|
| Target port | `8080` |
| CPU / memory | `0.5` / `1 Gi` |
| Scale | min `0`, max `1` |
| Env `SEMABRIDGE_ALLOW_LOCAL_DB` | `true` |
| Env `SEMABRIDGE_DEMO_MODE` | `true` |
| Env `AUTH_ENABLED` | `false` (the Entra sign-in in step 8 controls access) |
| Env `JWT_SECRET_KEY` | secret `jwt-secret` (any long random string) |

## Steps (portal.azure.com)

1. **Resource group:** Resource groups → Create → name `rg-semabridge-demo`, pick a region → Review + create.

2. **Container registry:** Container registries → Create.
   - Resource group: `rg-semabridge-demo`; name: unique, letters and digits only (e.g. `sbdemoacr01`);
     same region; Pricing plan: **Basic** → Review + create.
   - When created: Settings → **Access keys** → turn **Admin user** on.

3. **Container App (placeholder first):** Container Apps → Create → Container App.
   - Basics: resource group `rg-semabridge-demo`, name `sbdemo-app`, same region.
     Container Apps environment → Create new → name `sbdemo-env`, plan **Consumption**;
     on its Monitoring tab choose **Don't save logs** → Create.
   - Container tab: keep **Use quickstart image** ticked (replaced in step 5).
   - Ingress tab: Ingress **Enabled**, traffic **Accepting traffic from anywhere**, type HTTP,
     target port `80` for now.
   - Review + create.

4. **Secret:** open `sbdemo-app` → Settings → **Secrets** → Add → key `jwt-secret`,
   type Container Apps Secret, value: any long random string → Add.

5. **Connect GitHub:** `sbdemo-app` → Settings → **Continuous deployment**.
   - Sign in to GitHub and authorize Azure (an org admin may have to approve access to the org).
   - Organization `USEReady`, repository `semabridge`, branch `feature/migration_advisor`.
   - Registry: **Azure Container Registry** → the registry from step 2; image name `semabridge-demo`.
     The `Dockerfile` at the repo root is used.
   - Azure access: create a new service principal (or user-assigned identity).
   - **Start continuous deployment.** Azure adds a workflow file to the branch and runs it:
     watch GitHub → Actions. The first build takes about 10–15 minutes.

6. **Container settings** (after the GitHub Action succeeds): `sbdemo-app` → Application →
   **Containers** → **Edit and deploy** → select the container → Edit.
   - Check the image now comes from your registry (`semabridge-demo:...`).
   - CPU `0.5`, memory `1 Gi`.
   - Environment variables: add the four from the table; for `JWT_SECRET_KEY` choose
     **Reference a secret** → `jwt-secret`.
   - Save → **Create** (makes a new revision).

7. **Port and scale:**
   - Settings → **Ingress** → target port `8080` → Save.
   - Application → **Scale** → min replicas `0`, max replicas `1` → Save.

8. **Company sign-in:** Settings → **Authentication** → Add identity provider → **Microsoft**.
   - App registration: Create new; supported account types: **Current tenant – Single tenant**.
   - Restrict access: **Require authentication**; unauthenticated requests: **HTTP 302 redirect**.
   - Add.

9. **(Optional) only your team:** Microsoft Entra ID → Enterprise applications → open the app
   created in step 8 → Properties → **Assignment required: Yes** → Save → Users and groups →
   Add user/group → pick the team's group → Assign.

10. **Share:** `sbdemo-app` → Overview → **Application Url**. Open it, sign in with your company
    account. Open it a minute before a demo so it has woken up.

## Updating

Every push to `feature/migration_advisor` rebuilds and redeploys the demo automatically.
If the app stops loading after an update, check that Ingress still says target port `8080`.

## Run it locally

```bash
docker build -t semabridge-demo .
docker run --rm -p 8080:8080 -e SEMABRIDGE_ALLOW_LOCAL_DB=true -e SEMABRIDGE_DEMO_MODE=true \
  -e AUTH_ENABLED=false -e JWT_SECRET_KEY=local semabridge-demo
# open http://localhost:8080
```

The CLI alternative to these portal steps is `deploy/demo/deploy-azure.sh up`.

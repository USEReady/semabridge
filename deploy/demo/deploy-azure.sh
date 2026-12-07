#!/usr/bin/env bash
# Low-cost SemaBridge demo on Azure Container Apps, behind Microsoft Entra sign-in.
#
#   ./deploy/demo/deploy-azure.sh up        first time: creates everything, then deploys
#   ./deploy/demo/deploy-azure.sh update    later: rebuilds the image from this checkout and rolls it out
#   ./deploy/demo/deploy-azure.sh url       prints the app URL
#
# Cost: the app scales to zero when nobody uses it (Container Apps' monthly free grant covers about
# 100 hours of use at this size); the container registry (Basic) is about $5/month. No database
# server, no storage account, no log workspace.
# Trade-off: data lives inside the container. It resets to the shipped demo data whenever the app
# restarts or scales to zero, so anything created during a demo is gone afterwards.
#
# Needs: Azure CLI (az) signed in (az login) to the right subscription; run from the repo root.
set -euo pipefail

NAME="${NAME:-sbdemo}"                         # short, lowercase letters/digits: used in resource names
RG="${RG:-rg-semabridge-demo}"
LOCATION="${LOCATION:-eastus}"
TEAM_GROUP_ID="${TEAM_GROUP_ID:-}"             # optional: Entra group object id allowed to sign in

ACR="${NAME}acr$(echo -n "$RG" | shasum | cut -c1-6)"
ENVNAME="${NAME}-env"
APP="${NAME}-app"
TAG="$(git rev-parse --short HEAD)$(git diff --quiet || echo -dirty)"
IMAGE="$ACR.azurecr.io/semabridge-demo:$TAG"

log() { printf '\n== %s\n' "$*"; }

provision() {
  log "Resource group $RG ($LOCATION)"
  az group create -n "$RG" -l "$LOCATION" --output none
  log "Container registry $ACR (Basic)"
  az acr create -g "$RG" -n "$ACR" --sku Basic --admin-enabled true --output none
  log "Container Apps environment $ENVNAME (no log workspace)"
  az containerapp env show -g "$RG" -n "$ENVNAME" --output none 2>/dev/null \
    || az containerapp env create -g "$RG" -n "$ENVNAME" -l "$LOCATION" --logs-destination none --output none
}

build_image() {
  log "Building $IMAGE in Azure (az acr build; no local Docker needed)"
  az acr build --registry "$ACR" --image "semabridge-demo:$TAG" --file Dockerfile . --output none
}

deploy_app() {
  local acr_pw
  acr_pw="$(az acr credential show -n "$ACR" --query 'passwords[0].value' -o tsv)"
  if az containerapp show -g "$RG" -n "$APP" --output none 2>/dev/null; then
    log "Rolling out $IMAGE"
    az containerapp update -g "$RG" -n "$APP" --image "$IMAGE" --output none
    return
  fi
  log "Creating $APP"
  az containerapp create -g "$RG" -n "$APP" --environment "$ENVNAME" --image "$IMAGE" \
    --registry-server "$ACR.azurecr.io" --registry-username "$ACR" --registry-password "$acr_pw" \
    --ingress external --target-port 8080 \
    --cpu 0.5 --memory 1.0Gi --min-replicas 0 --max-replicas 1 \
    --secrets "jwt-secret=$(openssl rand -hex 32)" \
    --env-vars SEMABRIDGE_ALLOW_LOCAL_DB=true SEMABRIDGE_DEMO_MODE=true AUTH_ENABLED=false \
               JWT_SECRET_KEY=secretref:jwt-secret LOG_LEVEL=INFO \
    --output none
}

entra_signin() {
  local fqdn tenant app_id secret sp_id
  fqdn="$(az containerapp show -g "$RG" -n "$APP" --query properties.configuration.ingress.fqdn -o tsv)"
  tenant="$(az account show --query tenantId -o tsv)"
  app_id="$(az ad app list --display-name "$APP-signin" --query '[0].appId' -o tsv)"
  if [ -z "$app_id" ]; then
    log "Entra app registration $APP-signin (company accounts only)"
    app_id="$(az ad app create --display-name "$APP-signin" --sign-in-audience AzureADMyOrg \
      --web-redirect-uris "https://$fqdn/.auth/login/aad/callback" --enable-id-token-issuance true \
      --query appId -o tsv)"
    az ad sp create --id "$app_id" --output none
  fi
  secret="$(az ad app credential reset --id "$app_id" --display-name easyauth --years 1 --query password -o tsv)"
  az containerapp auth microsoft update -g "$RG" -n "$APP" --client-id "$app_id" --client-secret "$secret" \
    --tenant-id "$tenant" --issuer "https://login.microsoftonline.com/$tenant/v2.0" --yes --output none
  az containerapp auth update -g "$RG" -n "$APP" --enabled true \
    --unauthenticated-client-action RedirectToLoginPage --redirect-provider azureactivedirectory --output none

  if [ -n "$TEAM_GROUP_ID" ]; then
    log "Limiting sign-in to group $TEAM_GROUP_ID"
    sp_id="$(az ad sp show --id "$app_id" --query id -o tsv)"
    az ad sp update --id "$app_id" --set appRoleAssignmentRequired=true
    az rest --method POST --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$sp_id/appRoleAssignedTo" \
      --body "{\"principalId\":\"$TEAM_GROUP_ID\",\"resourceId\":\"$sp_id\",\"appRoleId\":\"00000000-0000-0000-0000-000000000000\"}" \
      --output none 2>/dev/null || echo "(group already assigned)"
  else
    echo "Anyone in your company's Entra tenant can sign in. Set TEAM_GROUP_ID to limit it to one group."
  fi
}

url() { echo "https://$(az containerapp show -g "$RG" -n "$APP" --query properties.configuration.ingress.fqdn -o tsv)"; }

command -v az >/dev/null || { echo "Azure CLI (az) not found: https://aka.ms/installazurecli" >&2; exit 1; }
az account show --output none 2>/dev/null || { echo "Run 'az login' first." >&2; exit 1; }
az extension add --name containerapp --upgrade --only-show-errors >/dev/null
echo "Subscription: $(az account show --query name -o tsv)   Resource group: $RG   Location: $LOCATION"

case "${1:-}" in
  up)     provision; build_image; deploy_app; entra_signin; log "Done: $(url)  (first visit after idle takes ~30-60s)" ;;
  update) build_image; deploy_app; log "Done: $(url)" ;;
  url)    url ;;
  *)      sed -n '2,14p' "$0"; exit 1 ;;
esac

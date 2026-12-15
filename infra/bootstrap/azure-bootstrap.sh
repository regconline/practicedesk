#!/usr/bin/env bash
# RegC PracticeDesk: one-time Azure setup for one environment.
#
# Run it in Azure Cloud Shell (Bash), signed in as the subscription owner:
#   curl -fsSL https://raw.githubusercontent.com/regconline/practicedesk/main/infra/bootstrap/azure-bootstrap.sh -o bootstrap.sh
#   bash bootstrap.sh staging
#
# What it does (safe to run again):
#   1. Registers the Azure resource providers PracticeDesk needs.
#   2. Creates the resource group in South Africa North.
#   3. Creates the Key Vault and generates the app secrets and the key-wrapping key INSIDE Azure.
#      No secret is printed, written to disk or sent to GitHub.
#   4. Creates a GitHub deployment identity that signs in with OpenID Connect (no stored password),
#      trusted only for this repository's "<environment>" GitHub environment.
#   5. Prints the five non-secret values to add as GitHub environment variables.
set -euo pipefail

ENVIRONMENT="${1:-staging}"
REPO="${GITHUB_REPO:-regconline/practicedesk}"
LOCATION="southafricanorth"

case "$ENVIRONMENT" in
  staging) LETTER="s"; KV_SKU="standard"; KEY_TYPE="RSA" ;;
  production) LETTER="p"; KV_SKU="premium"; KEY_TYPE="RSA-HSM" ;;
  *) echo "Usage: bash bootstrap.sh staging|production" >&2; exit 1 ;;
esac

RG="rg-practicedesk-${ENVIRONMENT}"
APP_NAME="practicedesk-github-${ENVIRONMENT}"

SUBSCRIPTION_ID="$(az account show --query id -o tsv)"
TENANT_ID="$(az account show --query tenantId -o tsv)"
ME="$(az ad signed-in-user show --query id -o tsv)"
echo "Subscription: $(az account show --query name -o tsv) ($SUBSCRIPTION_ID)"
echo "Environment:  $ENVIRONMENT in $LOCATION"

echo "1/5 Registering resource providers (can take a few minutes the first time)..."
for ns in Microsoft.App Microsoft.ContainerRegistry Microsoft.DBforPostgreSQL Microsoft.KeyVault \
          Microsoft.OperationalInsights Microsoft.Storage Microsoft.Network Microsoft.ManagedIdentity \
          Microsoft.Consumption; do
  az provider register --namespace "$ns" --wait --output none
done

echo "2/5 Resource group..."
az group create --name "$RG" --location "$LOCATION" --tags app=practicedesk env="$ENVIRONMENT" --output none
RG_ID="$(az group show --name "$RG" --query id -o tsv)"

echo "3/5 Key Vault, secrets and keys..."
SUFFIX="$(echo -n "$RG_ID" | sha256sum | cut -c1-10)"
KV_NAME="pdkv${LETTER}${SUFFIX}"
if ! az keyvault show --name "$KV_NAME" --output none 2>/dev/null; then
  az keyvault create --name "$KV_NAME" --resource-group "$RG" --location "$LOCATION" \
    --sku "$KV_SKU" --enable-rbac-authorization true --enable-purge-protection true \
    --retention-days 90 --enabled-for-template-deployment true --output none
fi
KV_ID="$(az keyvault show --name "$KV_NAME" --query id -o tsv)"

# Let the person running this script write secrets and keys (Key Vault Administrator on this vault only).
az role assignment create --assignee-object-id "$ME" --assignee-principal-type User \
  --role "Key Vault Administrator" --scope "$KV_ID" --output none 2>/dev/null || true
echo "   Waiting for the vault permission to take effect..."
for _ in $(seq 1 30); do
  if az keyvault secret list --vault-name "$KV_NAME" --output none 2>/dev/null; then break; fi
  sleep 10
done

new_secret() {  # name, length: create only if missing, so re-runs never rotate live secrets
  if ! az keyvault secret show --vault-name "$KV_NAME" --name "$1" --output none 2>/dev/null; then
    az keyvault secret set --vault-name "$KV_NAME" --name "$1" --output none \
      --value "$(openssl rand -base64 "$2" | tr -d '\n/+=' | cut -c1-"$2")"
    echo "   created secret $1"
  else
    echo "   kept existing secret $1"
  fi
}
new_secret django-secret-key 64
new_secret db-admin-password 40
new_secret db-app-password 40
new_secret blind-index-key 64

# Key-encryption key: wraps each practice's data key. Non-exportable.
if ! az keyvault key show --vault-name "$KV_NAME" --name practice-kek --output none 2>/dev/null; then
  az keyvault key create --vault-name "$KV_NAME" --name practice-kek --kty "$KEY_TYPE" --size 3072 \
    --ops wrapKey unwrapKey --output none
  echo "   created key practice-kek ($KEY_TYPE 3072)"
else
  echo "   kept existing key practice-kek"
fi

# Audit checkpoint signing key (ES256). Non-exportable.
if ! az keyvault key show --vault-name "$KV_NAME" --name audit-checkpoint --output none 2>/dev/null; then
  if [ "$KEY_TYPE" = "RSA-HSM" ]; then EC_TYPE="EC-HSM"; else EC_TYPE="EC"; fi
  az keyvault key create --vault-name "$KV_NAME" --name audit-checkpoint --kty "$EC_TYPE" --curve P-256 \
    --ops sign verify --output none
  echo "   created key audit-checkpoint ($EC_TYPE P-256)"
else
  echo "   kept existing key audit-checkpoint"
fi

# PDF seal certificate. Staging: self-signed in Key Vault (development trust only; key non-exportable).
# Production: replace with a certificate from a CA that Adobe trusts before launch (decision D3).
if [ "$ENVIRONMENT" = "staging" ] && ! az keyvault certificate show --vault-name "$KV_NAME" --name pdf-seal --output none 2>/dev/null; then
  POLICY="$(az keyvault certificate get-default-policy -o json | python3 -c '
import json,sys
p=json.load(sys.stdin)
p["keyProperties"].update({"exportable": False, "keySize": 3072, "keyType": "RSA", "reuseKey": False})
p["x509CertificateProperties"]["subject"]="CN=PracticeDesk STAGING seal (not trusted), O=RegC Digital"
p["x509CertificateProperties"]["validityInMonths"]=12
p["x509CertificateProperties"]["keyUsage"]=["digitalSignature","nonRepudiation"]
print(json.dumps(p))')"
  az keyvault certificate create --vault-name "$KV_NAME" --name pdf-seal --policy "$POLICY" --output none
  echo "   created staging certificate pdf-seal (self-signed, key non-exportable)"
fi

echo "4/5 GitHub deployment identity (OpenID Connect)..."
APP_ID="$(az ad app list --display-name "$APP_NAME" --query '[0].appId' -o tsv)"
if [ -z "$APP_ID" ]; then
  APP_ID="$(az ad app create --display-name "$APP_NAME" --sign-in-audience AzureADMyOrg --query appId -o tsv)"
fi
SP_ID="$(az ad sp show --id "$APP_ID" --query id -o tsv 2>/dev/null || az ad sp create --id "$APP_ID" --query id -o tsv)"
APP_OBJECT_ID="$(az ad app show --id "$APP_ID" --query id -o tsv)"
# GitHub sends either the classic subject or, for newer repositories, one with owner and repo IDs.
# Trust both, for this repository's environment only.
REPO_IDS="$(curl -fsSL "https://api.github.com/repos/${REPO}" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["owner"]["id"], d["id"])')"
OWNER_ID="${REPO_IDS% *}"; REPO_ID="${REPO_IDS#* }"
SUBJECTS=(
  "github-${ENVIRONMENT}|repo:${REPO}:environment:${ENVIRONMENT}"
  "github-${ENVIRONMENT}-ids|repo:${REPO%%/*}@${OWNER_ID}/${REPO#*/}@${REPO_ID}:environment:${ENVIRONMENT}"
)
for entry in "${SUBJECTS[@]}"; do
  CRED_NAME="${entry%%|*}"; SUBJECT="${entry#*|}"
  if ! az ad app federated-credential list --id "$APP_OBJECT_ID" --query "[?subject=='$SUBJECT']" -o tsv | grep -q .; then
    az ad app federated-credential create --id "$APP_OBJECT_ID" --parameters "{
      \"name\": \"${CRED_NAME}\",
      \"issuer\": \"https://token.actions.githubusercontent.com\",
      \"subject\": \"${SUBJECT}\",
      \"audiences\": [\"api://AzureADTokenExchange\"]
    }" --output none
    echo "   trusted GitHub subject ${SUBJECT}"
  fi
done

# Least privilege, scoped to this resource group only:
#   Contributor: create and update resources.
#   Role Based Access Control Administrator: grant the app's managed identity its roles
#     (limited by condition to the four data roles the template assigns).
#   AcrPush: push images.
az role assignment create --assignee-object-id "$SP_ID" --assignee-principal-type ServicePrincipal \
  --role Contributor --scope "$RG_ID" --output none 2>/dev/null || true
ALLOWED_ROLES="12338af0-0e69-4776-bea7-57ae8d297424, 4633458b-17de-408a-b874-0445c86b69e6, db79e9a7-68ee-4b58-9aeb-b90e7c24fcba, ba92f5b4-2d11-453d-a403-e96b0029c9fe, db58b8e5-c6ad-4a2a-8342-4190687cbf4a, 7f951dda-4ed3-4680-a7ca-43fe172d538d"
CONDITION="((!(ActionMatches{'Microsoft.Authorization/roleAssignments/write'})) OR (@Request[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals {${ALLOWED_ROLES}})) AND ((!(ActionMatches{'Microsoft.Authorization/roleAssignments/delete'})) OR (@Resource[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals {${ALLOWED_ROLES}}))"
# Recreate so re-runs pick up the current list of allowed roles.
az role assignment delete --assignee "$SP_ID" --role "Role Based Access Control Administrator" --scope "$RG_ID" --output none 2>/dev/null || true
az role assignment create --assignee-object-id "$SP_ID" --assignee-principal-type ServicePrincipal \
  --role "Role Based Access Control Administrator" --scope "$RG_ID" \
  --condition "$CONDITION" --condition-version 2.0 --output none 2>/dev/null || true
az role assignment create --assignee-object-id "$SP_ID" --assignee-principal-type ServicePrincipal \
  --role AcrPush --scope "$RG_ID" --output none 2>/dev/null || true

echo "5/5 Done."
cat <<EOF

Add these to GitHub: repository Settings > Environments > New environment "${ENVIRONMENT}" > Environment variables.
None of them is a secret.

  AZURE_CLIENT_ID        ${APP_ID}
  AZURE_TENANT_ID        ${TENANT_ID}
  AZURE_SUBSCRIPTION_ID  ${SUBSCRIPTION_ID}
  AZURE_RESOURCE_GROUP   ${RG}
  AZURE_KEY_VAULT_NAME   ${KV_NAME}

Then run the "Deploy" workflow in GitHub Actions and choose "${ENVIRONMENT}".
EOF

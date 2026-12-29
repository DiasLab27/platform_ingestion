# Deploying to Azure

Two Bicep files put the API on Azure Container Apps, with PostgreSQL, document storage and
secrets. They compile, and their settings are tested locally, but **they have not been deployed to
a real subscription yet**: try them in a separate resource group first.

| File | Creates | Deploy |
|---|---|---|
| [foundation.bicep](foundation.bicep) | Private network, PostgreSQL 17, storage account, Key Vault, API identity, logs, container environment | Once |
| [app.bicep](app.bicep) | The API, with migrations run before each start | Every release |

- The database is only reachable from the private network, and requires encrypted connections.
- Documents are read with the API's own identity. The storage account has no usable keys.
- The storage account and Key Vault have public addresses, protected by Microsoft Entra sign-in.
- The API signs in to PostgreSQL as its administrator, because creating a smaller role needs
  access to the private network.

**PDF ingestion is not included yet.** The published pipeline image fits the Consumption plan, but
these files do not run it. Until they do, ingest from your own machine (step 6).

## Before you start

You need the [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli), an Azure role
that may assign roles (such as Owner), an [Inngest Cloud](https://www.inngest.com) account and an
OpenAI API key. **These resources cost money from the moment they exist**, about $30 a month at the
default sizes, so consider setting a budget alert in the portal.

## Deploy

1. Sign in and create the resource group:

   ```bash
   az login
   for provider in App DBforPostgreSQL KeyVault ManagedIdentity Network OperationalInsights Storage; do
       az provider register --namespace "Microsoft.$provider" --wait
   done
   az group create --name docplatform --location francecentral
   ```

2. Create the foundation. This usually takes several minutes:

   ```bash
   az deployment group create --resource-group docplatform --template-file infra/azure/foundation.bicep \
     --parameters operatorObjectId="$(az ad signed-in-user show --query id --output tsv)" \
                  databasePassword="$(openssl rand -hex 24)"
   vault=$(az deployment group show -g docplatform -n foundation --query properties.outputs.vaultName.value -o tsv)
   storage=$(az deployment group show -g docplatform -n foundation --query properties.outputs.storageAccountName.value -o tsv)
   ```

3. Create a reviewer key with `uv run agentic-create-key --reviewer-id jane.doe --tenant-id acme`.
   Then store the four secrets. Each value is read without being shown or saved in the shell history:

   ```bash
   for secret in openai-api-key inngest-event-key inngest-signing-key review-api-keys; do
       printf '%s: ' "$secret"; read -rs value; echo
       az keyvault secret set --vault-name "$vault" --name "$secret" --value "$value" --output none
   done
   unset value
   ```

   `review-api-keys` is a JSON list on one line: `[{"reviewer_id": "jane.doe", ...}]`. A new
   permission can take a few minutes to work; if access is denied, try again.

4. Deploy the API with the digest shown in the CI summary:

   ```bash
   az deployment group create --resource-group docplatform --template-file infra/azure/app.bicep \
     --parameters image=ghcr.io/diaslab27/platform_ingestion/api@sha256:<digest> \
     --query properties.outputs.url.value --output tsv
   ```

   It prints the API's address. `<address>/health` should answer `{"status":"ok"}`. If not:

   ```bash
   az containerapp logs show -g docplatform -n docplatform-api --container migrate   # migrations
   az containerapp logs show -g docplatform -n docplatform-api --container api       # unsafe settings
   ```

5. In the Inngest dashboard, sync a new app with the address `<address>/api/inngest`.

6. Ingest a document from your machine, using your own Azure sign-in, and send it to the workflow:

   ```bash
   uv sync --extra parsers --extra inngest --extra cloud
   export AZURE_STORAGE_ACCOUNT_NAME="$storage" AGENTIC_DOCUMENT_ROOT=abfs://documents
   uv run pdf-ingest --document-id my-document --source-uri path/to/file.pdf --output-dir abfs://documents
   export AGENTIC_INNGEST_BASE_URL=https://inn.gs
   printf 'Inngest event key: '; read -rs AGENTIC_INNGEST_EVENT_KEY; export AGENTIC_INNGEST_EVENT_KEY
   uv run platform-inngest-send --tenant acme \
     --canonical abfs://documents/canonical/my-document.v1.canonical.json
   ```

   Set `PDF_INGEST_MALWARE_SCANNER=clamd` first for files you did not create yourself.

## Releases and changes

- **New release:** repeat step 4 with the new digest. Migrations run first; if they or the new
  version fail, the previous version keeps serving. Going back to an older image works only if the
  release had no migration.
- **New secret value:** set it as in step 3, then repeat step 4 and restart the active revision
  from the portal.
- **Changes to the foundation:** reuse the stored password, or the database password changes:

  ```bash
  az deployment group create -g docplatform --template-file infra/azure/foundation.bicep \
    --parameters operatorObjectId="$(az ad signed-in-user show --query id -o tsv)" \
                 databasePassword="$(az keyvault secret show --vault-name "$vault" --name database-password --query value -o tsv)"
  ```

- **Backups:** PostgreSQL can be restored to any moment of the last 14 days. Deleted documents
  can be restored for 14 days, and overwritten ones keep their earlier versions.
- **Remove everything:** `az group delete --name docplatform` permanently deletes the database and
  every document.

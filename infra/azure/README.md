# Deploying to Azure

Three Bicep files put the API and a PDF ingestion job on Azure Container Apps, with PostgreSQL,
document storage and secrets. They compile, and their settings are tested locally, but **they have
not been deployed to a real subscription yet**: try them in a separate resource group first.

| File | Creates | Deploy |
|---|---|---|
| [foundation.bicep](foundation.bicep) | Private network, PostgreSQL 17, storage account, Key Vault, identities, logs, container environment | Once |
| [app.bicep](app.bicep) | The API, with migrations run before each start | Every release |
| [ingest.bicep](ingest.bicep) | The PDF ingestion job, with a virus scanner next to it | Every release |

- The database is only reachable from the private network, and requires encrypted connections.
- The API and the job each read and write documents with their own identity. The storage account
  has no usable keys.
- The job opens untrusted files, so its containers get two secrets (database address and Inngest
  event key) and cannot read the Key Vault.
- The storage account and Key Vault have public addresses, protected by Microsoft Entra sign-in.
- The API and the job sign in to PostgreSQL as its administrator, because creating a smaller role
  needs access to the private network.

## Before you start

You need the [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli), an Azure role
that may assign roles (such as Owner), an [Inngest Cloud](https://www.inngest.com) account and an
OpenAI API key. **These resources cost money from the moment they exist**, about $30 a month at the
default sizes, plus about $0.32 for each hour the ingestion job runs, so consider setting a budget
alert in the portal.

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

6. Deploy the ingestion job with the digest of the pipeline image. This does not start it:

   ```bash
   az deployment group create --resource-group docplatform --template-file infra/azure/ingest.bicep \
     --parameters image=ghcr.io/diaslab27/platform_ingestion/pipeline@sha256:<digest>
   ```

## Ingest documents

Upload each PDF to `incoming/<tenant>/<name>.pdf`, then start the job:

```bash
az storage blob upload --auth-mode login --account-name "$storage" --container-name documents \
  --file path/to/report.pdf --name incoming/acme/report.pdf
az containerapp job start -g docplatform -n docplatform-ingest
```

The job scans each PDF for viruses, extracts its content, stores the results and sends the document
to the review workflow, where it is named `acme.report`. Reviewers of the tenant `acme` can see it.

- **Names:** the tenant uses lower-case letters, digits and `-`, and must match the tenant of the
  reviewer keys. The file name uses letters, digits, `.`, `_` and `-`, without spaces. Other files
  are skipped and reported.
- **Result:** the run is marked as failed if any file failed or was skipped; the others are still
  processed. The log has one line per file:

  ```bash
  az containerapp job execution list -g docplatform -n docplatform-ingest --output table
  az containerapp job logs show -g docplatform -n docplatform-ingest --container ingest --tail 300
  ```

  Azure removes finished runs after a while; their logs stay in the `docplatform-logs` workspace
  for 30 days.
- **Running it again** is safe. Unchanged files are scanned, but neither parsed nor sent again. A
  new version of a file becomes a new version of the document. Failed files are tried again, so
  delete rejected ones from `incoming/`.
- **Time limit:** a run is stopped after one hour (`timeoutSeconds`). The next run continues with
  the remaining files. Do not start two runs at the same time.
- **Check on the first run** that the execution ends as `Succeeded` soon after its last log line.
  The job stops its virus scanner to end; if that fails, it is billed until the time limit.

## Releases and changes

- **New release:** repeat steps 4 and 6 with the new digests, while no ingestion is running. Migrations run first; if they or the new
  version fail, the previous version keeps serving. Going back to an older image works only if the
  release had no migration.
- **New secret value:** set it as in step 3, then repeat steps 4 and 6 and restart the active revision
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

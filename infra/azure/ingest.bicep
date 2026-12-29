// The PDF ingestion job. It runs only when started, and costs nothing in between. Deploy
// after app.bicep, whose migrations it relies on, and again for every release. See README.md.

@description('Must match the name given to foundation.bicep.')
@minLength(3)
@maxLength(11)
param name string = 'docplatform'

param location string = resourceGroup().location

@description('Pipeline image with its digest: ghcr.io/diaslab27/platform_ingestion/pipeline@sha256:...')
param image string

@description('ClamAV with recent signatures; the job downloads newer ones when it starts.')
param scannerImage string = 'docker.io/clamav/clamav:1.5-debian13-slim'

@description('The job is stopped after this time. The next run continues with the remaining files.')
@minValue(600)
param timeoutSeconds int = 3600

var suffix = uniqueString(resourceGroup().id)

// Setting name -> name of the Key Vault secret.
var secrets = {
  AGENTIC_DATABASE_URL: 'database-url'
  AGENTIC_INNGEST_EVENT_KEY: 'inngest-event-key'
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: '${name}-env'
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: '${name}-ingest'
}

// May read the Key Vault. Azure uses it to fetch the secrets above.
resource secretsIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: '${name}-api'
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: take('${name}-${suffix}', 24)
}

resource storage 'Microsoft.Storage/storageAccounts@2024-01-01' existing = {
  name: take('${toLower(replace(name, '-', ''))}${suffix}', 24)
}

var settings = {
  AGENTIC_ENVIRONMENT: 'production'
  AGENTIC_INNGEST_BASE_URL: 'https://inn.gs'
  AGENTIC_DOCUMENT_ROOT: 'abfs://documents'
  AZURE_STORAGE_ACCOUNT_NAME: storage.name
  // Selects the identity used to sign in to the storage account.
  AZURE_CLIENT_ID: identity.properties.clientId
  PDF_INGEST_MALWARE_SCANNER: 'clamd'
}

resource job 'Microsoft.App/jobs@2025-01-01' = {
  name: '${name}-ingest'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {}, '${secretsIdentity.id}': {} }
  }
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      replicaTimeout: timeoutSeconds
      replicaRetryLimit: 0
      // The containers open untrusted files, so they cannot use the identity that reads secrets.
      identitySettings: [
        { identity: identity.id, lifecycle: 'Main' }
        { identity: secretsIdentity.id, lifecycle: 'None' }
      ]
      secrets: map(items(secrets), item => {
        name: item.value
        keyVaultUrl: '${vault.properties.vaultUri}secrets/${item.value}'
        identity: secretsIdentity.id
      })
    }
    template: {
      containers: [
        {
          name: 'ingest'
          image: image
          // The job ends when both containers have ended, so this one stops the scanner.
          command: ['platform-ingest']
          args: ['--stop-scanner']
          env: concat(
            map(items(settings), item => { name: item.key, value: item.value }),
            map(items(secrets), item => { name: item.key, secretRef: item.value })
          )
          resources: { cpu: json('2'), memory: '4Gi' }
        }
        {
          // Reached on localhost:3310. The image's entrypoint applies the CLAMD_CONF settings.
          name: 'clamav'
          image: scannerImage
          args: ['sh', '-c', 'freshclam --stdout || echo "Using the signatures in the image"; exec clamd --foreground']
          env: [
            // Report files that exceed a scan limit instead of passing them as clean.
            { name: 'CLAMD_CONF_AlertExceedsMax', value: 'yes' }
            { name: 'CLAMD_CONF_EnableShutdownCommand', value: 'yes' }
          ]
          resources: { cpu: json('1'), memory: '2Gi' }
        }
      ]
    }
  }
}

output jobName string = job.name

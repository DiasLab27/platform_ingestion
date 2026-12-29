// The API. Deploy after foundation.bicep and again for every release. See README.md.

@description('Must match the name given to foundation.bicep.')
@minLength(3)
@maxLength(11)
param name string = 'docplatform'

param location string = resourceGroup().location

@description('API image with its digest: ghcr.io/diaslab27/platform_ingestion/api@sha256:...')
param image string

param llmModel string = 'gpt-4o-mini'

@description('hash works offline; openai sends the text of approved documents to OpenAI.')
@allowed(['hash', 'openai'])
param embeddingProvider string = 'hash'

@description('Fixed at one replica by default: rate limits are counted per replica.')
@minValue(1)
param maxReplicas int = 1

var suffix = uniqueString(resourceGroup().id)
var appName = '${name}-api'

// Setting name -> name of the Key Vault secret.
var secrets = {
  AGENTIC_DATABASE_URL: 'database-url'
  AGENTIC_CHECKPOINT_DATABASE_URL: 'checkpoint-database-url'
  AGENTIC_INNGEST_EVENT_KEY: 'inngest-event-key'
  AGENTIC_INNGEST_SIGNING_KEY: 'inngest-signing-key'
  AGENTIC_REVIEW_API_KEYS: 'review-api-keys'
  OPENAI_API_KEY: 'openai-api-key'
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: '${name}-env'
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: appName
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: take('${name}-${suffix}', 24)
}

resource storage 'Microsoft.Storage/storageAccounts@2024-01-01' existing = {
  name: take('${toLower(replace(name, '-', ''))}${suffix}', 24)
}

var host = '${appName}.${environment.properties.defaultDomain}'

var settings = {
  AGENTIC_ENVIRONMENT: 'production'
  AGENTIC_LLM_PROVIDER: 'openai'
  AGENTIC_LLM_MODEL: llmModel
  AGENTIC_EMBEDDING_PROVIDER: embeddingProvider
  AGENTIC_INNGEST_DEV: 'false'
  AGENTIC_INNGEST_BASE_URL: 'https://inn.gs'
  // Behind the ingress the API cannot see its own public address.
  INNGEST_SERVE_ORIGIN: 'https://${host}'
  AGENTIC_DOCUMENT_ROOT: 'abfs://documents'
  AZURE_STORAGE_ACCOUNT_NAME: storage.name
  // Selects the identity used to sign in to the storage account.
  AZURE_CLIENT_ID: identity.properties.clientId
}

var environmentVariables = concat(
  map(items(settings), item => { name: item.key, value: item.value }),
  map(items(secrets), item => { name: item.key, secretRef: item.value })
)

resource api 'Microsoft.App/containerApps@2024-03-01' = {
  name: appName
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      // The previous revision serves requests until the new one is ready.
      activeRevisionsMode: 'Single'
      ingress: { external: true, targetPort: 8000, allowInsecure: false }
      secrets: map(items(secrets), item => {
        name: item.value
        keyVaultUrl: '${vault.properties.vaultUri}secrets/${item.value}'
        identity: identity.id
      })
    }
    template: {
      // Applies pending migrations before the API starts. A lock makes this safe for
      // several replicas, and a failure keeps the previous revision running.
      initContainers: [
        {
          name: 'migrate'
          image: image
          command: ['platform-initdb']
          env: environmentVariables
          resources: { cpu: json('0.5'), memory: '1Gi' }
        }
      ]
      containers: [
        {
          name: 'api'
          image: image
          env: environmentVariables
          resources: { cpu: json('0.5'), memory: '1Gi' }
          probes: [
            {
              type: 'Startup'
              httpGet: { path: '/health', port: 8000 }
              periodSeconds: 5
              failureThreshold: 24
            }
            { type: 'Readiness', httpGet: { path: '/health', port: 8000 } }
            { type: 'Liveness', httpGet: { path: '/health', port: 8000 }, periodSeconds: 30 }
          ]
        }
      ]
      scale: { minReplicas: 1, maxReplicas: maxReplicas }
    }
  }
}

output url string = 'https://${host}'

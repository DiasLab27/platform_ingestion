// Long-lived resources: network, database, document storage, secrets and the container
// environment. Deploy once, before app.bicep. See README.md.

@description('Prefix of the resource names.')
@minLength(3)
@maxLength(11)
param name string = 'docplatform'

param location string = resourceGroup().location

@description('Object ID of the person or group that sets the secrets and reads the documents.')
param operatorObjectId string

@allowed(['User', 'Group', 'ServicePrincipal'])
param operatorType string = 'User'

@secure()
@minLength(16)
param databasePassword string

param databaseSku string = 'Standard_B1ms'

@allowed(['Burstable', 'GeneralPurpose', 'MemoryOptimized'])
param databaseTier string = 'Burstable'

var suffix = uniqueString(resourceGroup().id)
var databaseUser = 'platform'
var databaseName = 'platform'
var containerName = 'documents'

var roles = {
  secretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
  secretsOfficer: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
  blobContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
}

// --- Network: the database is only reachable from inside it --------------------------

resource network 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: '${name}-vnet'
  location: location
  properties: {
    addressSpace: { addressPrefixes: ['10.20.0.0/16'] }
    subnets: [
      {
        name: 'apps'
        properties: {
          addressPrefix: '10.20.0.0/26'
          delegations: [
            { name: 'apps', properties: { serviceName: 'Microsoft.App/environments' } }
          ]
        }
      }
      {
        name: 'database'
        properties: {
          addressPrefix: '10.20.1.0/28'
          delegations: [
            { name: 'database', properties: { serviceName: 'Microsoft.DBforPostgreSQL/flexibleServers' } }
          ]
        }
      }
    ]
  }

  resource apps 'subnets' existing = { name: 'apps' }
  resource database 'subnets' existing = { name: 'database' }
}

resource databaseDns 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: '${name}.private.postgres.database.azure.com'
  location: 'global'

  resource link 'virtualNetworkLinks' = {
    name: 'network'
    location: 'global'
    properties: { registrationEnabled: false, virtualNetwork: { id: network.id } }
  }
}

// --- Database ------------------------------------------------------------------------

resource database 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: '${name}-${suffix}'
  location: location
  sku: { name: databaseSku, tier: databaseTier }
  properties: {
    version: '17'
    administratorLogin: databaseUser
    administratorLoginPassword: databasePassword
    storage: { storageSizeGB: 32, autoGrow: 'Enabled' }
    backup: { backupRetentionDays: 14, geoRedundantBackup: 'Disabled' }
    network: {
      delegatedSubnetResourceId: network::database.id
      privateDnsZoneArmResourceId: databaseDns.id
    }
  }
  dependsOn: [databaseDns::link]

  // Lets the first migration enable pgvector.
  resource extensions 'configurations' = {
    name: 'azure.extensions'
    properties: { value: 'VECTOR', source: 'user-override' }
  }

  resource platform 'databases' = {
    name: databaseName
    // The server accepts one change at a time.
    dependsOn: [extensions]
  }
}

// --- Documents: signing in with an identity is the only way in, there are no keys ----

resource storage 'Microsoft.Storage/storageAccounts@2024-01-01' = {
  name: take('${toLower(replace(name, '-', ''))}${suffix}', 24)
  location: location
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    accessTier: 'Hot'
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }

  resource blobs 'blobServices' = {
    name: 'default'
    properties: {
      isVersioningEnabled: true
      deleteRetentionPolicy: { enabled: true, days: 14 }
      containerDeleteRetentionPolicy: { enabled: true, days: 14 }
    }

    resource documents 'containers' = { name: containerName }
  }
}

// --- Identities of the API and the ingestion job, and what they may do ----------------

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${name}-api'
  location: location
}

resource apiReadsAndWritesDocuments 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: storage::blobs::documents
  name: guid(storage.id, identity.id, roles.blobContributor)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobContributor)
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource ingestIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${name}-ingest'
  location: location
}

resource ingestReadsAndWritesDocuments 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: storage::blobs::documents
  name: guid(storage.id, ingestIdentity.id, roles.blobContributor)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobContributor)
    principalId: ingestIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource operatorReadsAndWritesDocuments 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: storage::blobs::documents
  name: guid(storage.id, operatorObjectId, roles.blobContributor)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobContributor)
    principalId: operatorObjectId
    principalType: operatorType
  }
}

// --- Secrets -------------------------------------------------------------------------

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: take('${name}-${suffix}', 24)
  location: location
  properties: {
    tenantId: tenant().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
  }

  // Kept so that this file can be deployed again with the same password.
  resource password 'secrets' = {
    name: 'database-password'
    properties: { value: databasePassword }
  }

  // The two drivers name the TLS setting differently.
  resource databaseUrl 'secrets' = {
    name: 'database-url'
    properties: {
      value: 'postgresql+asyncpg://${databaseUser}:${uriComponent(databasePassword)}@${database.properties.fullyQualifiedDomainName}:5432/${databaseName}?ssl=require'
    }
  }

  resource checkpointDatabaseUrl 'secrets' = {
    name: 'checkpoint-database-url'
    properties: {
      value: 'postgresql://${databaseUser}:${uriComponent(databasePassword)}@${database.properties.fullyQualifiedDomainName}:5432/${databaseName}?sslmode=require'
    }
  }
}

resource apiReadsSecrets 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: vault
  name: guid(vault.id, identity.id, roles.secretsUser)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.secretsUser)
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource operatorSetsSecrets 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: vault
  name: guid(vault.id, operatorObjectId, roles.secretsOfficer)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.secretsOfficer)
    principalId: operatorObjectId
    principalType: operatorType
  }
}

// --- Container environment and its logs ----------------------------------------------

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${name}-logs'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    // Stops a runaway log from becoming a surprise bill.
    workspaceCapping: { dailyQuotaGb: 1 }
  }
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${name}-env'
  location: location
  properties: {
    vnetConfiguration: { infrastructureSubnetId: network::apps.id, internal: false }
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

output vaultName string = vault.name
output storageAccountName string = storage.name

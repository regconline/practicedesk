// RegC PracticeDesk infrastructure, one environment per resource group.
// Everything holding personal information is pinned to South Africa North (spec Part 2).
//
// The Key Vault and its secrets and keys are created once by infra/bootstrap/azure-bootstrap.sh,
// so no secret ever passes through GitHub. This template only references them.
//
// Deploy in two passes (the Deploy workflow does this):
//   1. deployApps=false  -> network, database, storage, registry, identity, environment
//   2. deployApps=true   -> web app and jobs, after the image has been pushed
targetScope = 'resourceGroup'

@allowed(['staging', 'production'])
param environment string

@description('Must stay South Africa North unless the owner approves otherwise in writing.')
@allowed(['southafricanorth'])
param location string = 'southafricanorth'

@description('Name of the Key Vault created by the bootstrap script.')
param keyVaultName string

param deployApps bool = false

@description('Image for the jobs (migrate, outbox). Required when deployApps is true.')
param image string = ''

@description('Image the web app keeps running during this deployment. The workflow switches it after migrations succeed.')
param webImage string = ''

@description('Staff app host name, e.g. practicedesk.regcdigital.co.za. Booking hosts come from the database.')
param primaryHost string = ''

@description('PostgreSQL administrator (migrations only). The app uses a separate non-owner role.')
param dbAdminLogin string = 'pd_migrator'

@description('Geo-redundant backup to South Africa West. Only settable at server creation; may be unavailable on B1MS.')
param geoRedundantBackup bool = false

@description('Monthly budget in the billing currency (ZAR for a South African account). Alerts fire at R100, R300 and R500.')
param budgetAmount int = 500

@description('First day of a month, not in the past.')
param budgetStartDate string = '2026-12-01'

param alertEmail string = 'regconline@gmail.com'

var prefix = 'pd-${environment}'
var suffix = uniqueString(resourceGroup().id)
var isProd = environment == 'production'
var envLetter = isProd ? 'p' : 's'

// ---------- Monitoring ----------
resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${prefix}-logs'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: isProd ? 2 : 1 }
  }
}

// ---------- Identity ----------
resource appIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-app-id'
  location: location
}

// ---------- Key Vault (created by bootstrap) ----------
resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: keyVaultName
}

// Key Vault Crypto User: wrap/unwrap practice data keys; keys stay non-exportable.
resource vaultCrypto 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, appIdentity.id, 'crypto-user')
  scope: vault
  properties: {
    principalId: appIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '12338af0-0e69-4776-bea7-57ae8d297424')
  }
}

// Key Vault Secrets User: read app secrets.
resource vaultSecrets 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, appIdentity.id, 'secrets-user')
  scope: vault
  properties: {
    principalId: appIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
  }
}

// Key Vault Certificate User: read the public part of the PDF seal certificate.
resource vaultCerts 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, appIdentity.id, 'certificate-user')
  scope: vault
  properties: {
    principalId: appIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'db79e9a7-68ee-4b58-9aeb-b90e7c24fcba')
  }
}

// ---------- Network: the database has no public endpoint ----------
resource vnet 'Microsoft.Network/virtualNetworks@2024-01-01' = {
  name: '${prefix}-vnet'
  location: location
  properties: {
    addressSpace: { addressPrefixes: ['10.40.0.0/16'] }
    subnets: [
      {
        name: 'apps'
        properties: {
          addressPrefix: '10.40.0.0/23'
          delegations: [{ name: 'apps', properties: { serviceName: 'Microsoft.App/environments' } }]
        }
      }
      {
        name: 'db'
        properties: {
          addressPrefix: '10.40.2.0/24'
          delegations: [{ name: 'db', properties: { serviceName: 'Microsoft.DBforPostgreSQL/flexibleServers' } }]
        }
      }
    ]
  }
}

resource dbDns 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: '${prefix}-${take(suffix, 6)}.private.postgres.database.azure.com'
  location: 'global'
}

resource dbDnsLink 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = {
  parent: dbDns
  name: '${prefix}-vnet-link'
  location: 'global'
  properties: { registrationEnabled: false, virtualNetwork: { id: vnet.id } }
}

// ---------- Database ----------
module database 'modules/database.bicep' = {
  name: '${prefix}-database'
  params: {
    name: '${prefix}-db-${take(suffix, 6)}'
    location: location
    subnetId: vnet.properties.subnets[1].id
    privateDnsZoneId: dbDns.id
    adminLogin: dbAdminLogin
    adminPassword: vault.getSecret('db-admin-password')
    geoRedundantBackup: geoRedundantBackup
  }
  dependsOn: [dbDnsLink]
}

// ---------- Storage ----------
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: 'pdst${envLetter}${take(suffix, 12)}'
  location: location
  kind: 'StorageV2'
  sku: { name: isProd ? 'Standard_GRS' : 'Standard_LRS' } // GRS pairs with South Africa West (stays in SA)
  properties: {
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    allowCrossTenantReplication: false
    defaultToOAuthAuthentication: true
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
  properties: {
    isVersioningEnabled: true
    deleteRetentionPolicy: { enabled: true, days: 30 }
    containerDeleteRetentionPolicy: { enabled: true, days: 30 }
  }
}

resource containers 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = [
  for c in ['uploads', 'quarantine', 'documents', 'exports', 'db-dumps']: {
    parent: blobService
    name: c
    properties: { publicAccess: 'None' }
  }
]

// Audit checkpoints: write-once (time-based immutability). App administrators cannot change them.
resource auditContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: 'audit-checkpoints'
  properties: {
    publicAccess: 'None'
    immutableStorageWithVersioning: { enabled: true }
  }
}

resource auditImmutability 'Microsoft.Storage/storageAccounts/blobServices/containers/immutabilityPolicies@2023-05-01' = {
  parent: auditContainer
  name: 'default'
  properties: {
    immutabilityPeriodSinceCreationInDays: isProd ? 2555 : 7 // 7 years in production
    allowProtectedAppendWrites: false
  }
}

// Storage Blob Data Contributor for the app identity (user-delegation SAS, no account keys).
resource blobRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, appIdentity.id, 'blob-contributor')
  scope: storage
  properties: {
    principalId: appIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'ba92f5b4-2d11-453d-a403-e96b0029c9fe')
  }
}

// Storage Blob Delegator: needed to issue short-lived user-delegation SAS links.
resource blobDelegator 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, appIdentity.id, 'blob-delegator')
  scope: storage
  properties: {
    principalId: appIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'db58b8e5-c6ad-4a2a-8342-4190687cbf4a')
  }
}

// ---------- Container registry ----------
resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'pdacr${envLetter}${take(suffix, 10)}'
  location: location
  sku: { name: 'Standard' }
  properties: { adminUserEnabled: false }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, appIdentity.id, 'acr-pull')
  scope: registry
  properties: {
    principalId: appIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
  }
}

// ---------- Container Apps environment (in the VNet, Consumption profile) ----------
resource appEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${prefix}-env'
  location: location
  properties: {
    vnetConfiguration: { infrastructureSubnetId: vnet.properties.subnets[0].id, internal: false }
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

// ---------- Apps and jobs (second pass) ----------
var appEnvVars = [
  { name: 'DJANGO_SETTINGS_MODULE', value: 'config.settings' }
  { name: 'DJANGO_ENV', value: environment }
  { name: 'DJANGO_PRIMARY_HOST', value: primaryHost }
  { name: 'DB_HOST', value: database.outputs.fqdn }
  { name: 'DB_NAME', value: 'practicedesk' }
  { name: 'DB_SSLMODE', value: 'require' }
  { name: 'AZURE_CLIENT_ID', value: appIdentity.properties.clientId }
  { name: 'AZURE_KEY_VAULT_URL', value: vault.properties.vaultUri }
  { name: 'AZURE_STORAGE_ACCOUNT', value: storage.name }
  { name: 'KEY_PROVIDER', value: 'azure' }
  { name: 'DJANGO_SECRET_KEY', secretRef: 'django-secret-key' }
  { name: 'FIELD_BLIND_INDEX_KEY', secretRef: 'blind-index-key' }
]

var appDbVars = [
  { name: 'DB_USER', value: 'pd_app' }
  { name: 'DB_PASSWORD', secretRef: 'db-app-password' }
]

var kvSecrets = [
  { name: 'django-secret-key', keyVaultUrl: '${vault.properties.vaultUri}secrets/django-secret-key', identity: appIdentity.id }
  { name: 'db-app-password', keyVaultUrl: '${vault.properties.vaultUri}secrets/db-app-password', identity: appIdentity.id }
  { name: 'blind-index-key', keyVaultUrl: '${vault.properties.vaultUri}secrets/blind-index-key', identity: appIdentity.id }
]

var registries = [{ server: registry.properties.loginServer, identity: appIdentity.id }]

resource web 'Microsoft.App/containerApps@2024-03-01' = if (deployApps) {
  name: '${prefix}-web'
  location: location
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${appIdentity.id}': {} } }
  properties: {
    managedEnvironmentId: appEnv.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: true, targetPort: 8000, transport: 'auto', allowInsecure: false }
      registries: registries
      secrets: kvSecrets
    }
    template: {
      containers: [
        {
          name: 'web'
          image: empty(webImage) ? image : webImage
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: concat(appEnvVars, appDbVars)
          probes: [
            { type: 'Startup', httpGet: { path: '/healthz', port: 8000 }, periodSeconds: 5, failureThreshold: 24 }
            { type: 'Liveness', httpGet: { path: '/healthz', port: 8000 }, periodSeconds: 30 }
          ]
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 1 } // free-tier start (spec Part 2); raise when cold starts hurt
    }
  }
  dependsOn: [acrPull, vaultSecrets, vaultCrypto, blobRole]
}

// Outbox sender and reminders every 5 minutes. Jobs must be idempotent and use row locks.
resource outboxJob 'Microsoft.App/jobs@2024-03-01' = if (deployApps) {
  name: '${prefix}-outbox'
  location: location
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${appIdentity.id}': {} } }
  properties: {
    environmentId: appEnv.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Schedule'
      scheduleTriggerConfig: { cronExpression: '*/5 * * * *', parallelism: 1, replicaCompletionCount: 1 }
      replicaTimeout: 240
      replicaRetryLimit: 1
      registries: registries
      secrets: kvSecrets
    }
    template: {
      containers: [
        {
          name: 'outbox'
          image: image
          command: ['python', 'manage.py', 'run_scheduled_jobs']
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: concat(appEnvVars, appDbVars)
        }
      ]
    }
  }
  dependsOn: [acrPull, vaultSecrets, vaultCrypto, blobRole]
}

// Manual job: creates the non-owner app role, then migrates as the owner role, before each rollout.
resource migrateJob 'Microsoft.App/jobs@2024-03-01' = if (deployApps) {
  name: '${prefix}-migrate'
  location: location
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${appIdentity.id}': {} } }
  properties: {
    environmentId: appEnv.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      replicaTimeout: 900
      replicaRetryLimit: 0
      registries: registries
      secrets: concat(kvSecrets, [
        { name: 'db-admin-password', keyVaultUrl: '${vault.properties.vaultUri}secrets/db-admin-password', identity: appIdentity.id }
      ])
    }
    template: {
      containers: [
        {
          name: 'migrate'
          image: image
          command: ['python', 'manage.py', 'deploy_database']
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: concat(appEnvVars, [
            { name: 'DB_USER', value: dbAdminLogin }
            { name: 'DB_PASSWORD', secretRef: 'db-admin-password' }
            { name: 'APP_DB_USER', value: 'pd_app' }
            { name: 'APP_DB_PASSWORD', secretRef: 'db-app-password' }
          ])
        }
      ]
    }
  }
  dependsOn: [acrPull, vaultSecrets, vaultCrypto, blobRole]
}

// ---------- Cost guardrail ----------
resource budget 'Microsoft.Consumption/budgets@2023-11-01' = {
  name: '${prefix}-budget'
  properties: {
    category: 'Cost'
    amount: budgetAmount
    timeGrain: 'Monthly'
    timePeriod: { startDate: budgetStartDate }
    notifications: {
      r100: { enabled: true, operator: 'GreaterThan', threshold: 20, contactEmails: [alertEmail] }
      r300: { enabled: true, operator: 'GreaterThan', threshold: 60, contactEmails: [alertEmail] }
      r500: { enabled: true, operator: 'GreaterThan', threshold: 100, contactEmails: [alertEmail] }
      forecast100: { enabled: true, operator: 'GreaterThan', threshold: 100, thresholdType: 'Forecasted', contactEmails: [alertEmail] }
    }
  }
}

output registryName string = registry.name
output registryServer string = registry.properties.loginServer
output keyVaultUri string = vault.properties.vaultUri
output storageAccount string = storage.name
output databaseHost string = database.outputs.fqdn
output environmentDomain string = appEnv.properties.defaultDomain
output webUrl string = deployApps ? 'https://${web!.properties.configuration.ingress.fqdn}' : ''

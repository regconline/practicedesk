// RegC PracticeDesk infrastructure, one environment per resource group.
// Everything holding personal information is pinned to South Africa North (spec Part 2).
targetScope = 'resourceGroup'

@allowed(['staging', 'production'])
param environment string

@description('Must stay South Africa North unless the owner approves otherwise in writing.')
@allowed(['southafricanorth'])
param location string = 'southafricanorth'

@description('Container image to run, e.g. myacr.azurecr.io/practicedesk:<sha>. Empty uses a placeholder for first deploy.')
param image string = ''

@description('PostgreSQL administrator (migrations only). The app uses a separate non-owner role.')
param dbAdminLogin string = 'pd_migrator'

@secure()
param dbAdminPassword string

@description('Geo-redundant backup to South Africa West. Only settable at server creation; may be unavailable on the free B1MS tier.')
param geoRedundantBackup bool = false

@description('Monthly budget in the billing currency (ZAR for a South African account). Alerts fire at R100, R300 and R500.')
param budgetAmount int = 500

param budgetStartDate string = '2027-01-01'
param alertEmail string = 'regconline@gmail.com'

var prefix = 'pd-${environment}'
var suffix = uniqueString(resourceGroup().id)
var isProd = environment == 'production'
var placeholderImage = 'mcr.microsoft.com/k8se/quickstart:latest'

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${prefix}-logs'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: isProd ? 2 : 1 }
  }
}

resource appIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-app-id'
  location: location
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'pdkv${environment == 'production' ? 'p' : 's'}${take(suffix, 10)}'
  location: location
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: isProd ? 'premium' : 'standard' } // premium = HSM-backed seal key
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 90
    enablePurgeProtection: true
    publicNetworkAccess: 'Enabled'
  }
}

// Key Vault Crypto User: wrap/unwrap practice data keys and sign with the seal key; cannot export keys.
resource vaultCrypto 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, appIdentity.id, 'crypto-user')
  scope: vault
  properties: {
    principalId: appIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '12338af0-0e69-4776-bea7-57ae8d297424')
  }
}

// Key Vault Secrets User: read app secrets (Django secret key, DB app password, gateway keys).
resource vaultSecrets 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, appIdentity.id, 'secrets-user')
  scope: vault
  properties: {
    principalId: appIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
  }
}

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: 'pdst${environment == 'production' ? 'p' : 's'}${take(suffix, 12)}'
  location: location
  kind: 'StorageV2'
  sku: { name: isProd ? 'Standard_GRS' : 'Standard_LRS' } // GRS pairs with South Africa West (stays in SA)
  properties: {
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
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
  for c in ['uploads', 'quarantine', 'documents', 'exports', 'audit-checkpoints', 'db-dumps']: {
    parent: blobService
    name: c
    properties: { publicAccess: 'None' }
  }
]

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

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'pdacr${environment == 'production' ? 'p' : 's'}${take(suffix, 10)}'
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

resource db 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: '${prefix}-db-${take(suffix, 6)}'
  location: location
  sku: { name: 'Standard_B1ms', tier: 'Burstable' } // free 750 h/month for 12 months
  properties: {
    version: '16'
    administratorLogin: dbAdminLogin
    administratorLoginPassword: dbAdminPassword
    storage: { storageSizeGB: 32, autoGrow: 'Disabled' }
    backup: { backupRetentionDays: 7, geoRedundantBackup: geoRedundantBackup ? 'Enabled' : 'Disabled' }
    highAvailability: { mode: 'Disabled' }
    authConfig: { activeDirectoryAuth: 'Disabled', passwordAuth: 'Enabled' }
  }
}

resource dbName 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: db
  name: 'practicedesk'
}

resource dbRequireTls 'Microsoft.DBforPostgreSQL/flexibleServers/configurations@2024-08-01' = {
  parent: db
  name: 'require_secure_transport'
  properties: { value: 'on', source: 'user-override' }
}

// Allow Azure services to connect (Container Apps outbound). Phase 10 moves to private networking.
resource dbAzureAccess 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = {
  parent: db
  name: 'AllowAzureServices'
  properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
}

resource appEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${prefix}-env'
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

var commonEnv = [
  { name: 'DJANGO_SETTINGS_MODULE', value: 'config.settings' }
  { name: 'DB_HOST', value: db.properties.fullyQualifiedDomainName }
  { name: 'DB_NAME', value: 'practicedesk' }
  { name: 'DB_USER', value: 'pd_app' }
  { name: 'DB_SSLMODE', value: 'require' }
  { name: 'AZURE_CLIENT_ID', value: appIdentity.properties.clientId }
  { name: 'AZURE_KEY_VAULT_URL', value: vault.properties.vaultUri }
  { name: 'AZURE_STORAGE_ACCOUNT', value: storage.name }
  { name: 'DJANGO_SECRET_KEY', secretRef: 'django-secret-key' }
  { name: 'DB_PASSWORD', secretRef: 'db-app-password' }
]

var kvSecrets = [
  { name: 'django-secret-key', keyVaultUrl: '${vault.properties.vaultUri}secrets/django-secret-key', identity: appIdentity.id }
  { name: 'db-app-password', keyVaultUrl: '${vault.properties.vaultUri}secrets/db-app-password', identity: appIdentity.id }
]

resource web 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${prefix}-web'
  location: location
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${appIdentity.id}': {} } }
  properties: {
    managedEnvironmentId: appEnv.id
    configuration: {
      ingress: { external: true, targetPort: 8000, transport: 'auto', allowInsecure: false }
      registries: [{ server: registry.properties.loginServer, identity: appIdentity.id }]
      secrets: kvSecrets
    }
    template: {
      containers: [
        {
          name: 'web'
          image: empty(image) ? placeholderImage : image
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: commonEnv
          probes: [
            { type: 'Liveness', httpGet: { path: '/healthz', port: 8000 }, periodSeconds: 30 }
          ]
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 1 } // free-tier start (spec Part 2); raise when cold starts hurt
    }
  }
  dependsOn: [acrPull, vaultSecrets]
}

// Outbox sender and reminders every 5 minutes. Jobs must be idempotent and use row locks.
resource outboxJob 'Microsoft.App/jobs@2024-03-01' = {
  name: '${prefix}-outbox'
  location: location
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${appIdentity.id}': {} } }
  properties: {
    environmentId: appEnv.id
    configuration: {
      triggerType: 'Schedule'
      scheduleTriggerConfig: { cronExpression: '*/5 * * * *', parallelism: 1, replicaCompletionCount: 1 }
      replicaTimeout: 240
      replicaRetryLimit: 1
      registries: [{ server: registry.properties.loginServer, identity: appIdentity.id }]
      secrets: kvSecrets
    }
    template: {
      containers: [
        {
          name: 'outbox'
          image: empty(image) ? placeholderImage : image
          command: ['python', 'manage.py', 'run_outbox']
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: commonEnv
        }
      ]
    }
  }
  dependsOn: [acrPull, vaultSecrets]
}

// Manual job: migrations run as the owner role before each rollout.
resource migrateJob 'Microsoft.App/jobs@2024-03-01' = {
  name: '${prefix}-migrate'
  location: location
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${appIdentity.id}': {} } }
  properties: {
    environmentId: appEnv.id
    configuration: {
      triggerType: 'Manual'
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      replicaTimeout: 600
      replicaRetryLimit: 0
      registries: [{ server: registry.properties.loginServer, identity: appIdentity.id }]
      secrets: concat(kvSecrets, [
        { name: 'db-admin-password', keyVaultUrl: '${vault.properties.vaultUri}secrets/db-admin-password', identity: appIdentity.id }
      ])
    }
    template: {
      containers: [
        {
          name: 'migrate'
          image: empty(image) ? placeholderImage : image
          command: ['python', 'manage.py', 'migrate', '--noinput']
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: concat(commonEnv, [
            { name: 'DB_MIGRATION_USER', value: dbAdminLogin }
            { name: 'DB_MIGRATION_PASSWORD', secretRef: 'db-admin-password' }
          ])
        }
      ]
    }
  }
  dependsOn: [acrPull, vaultSecrets]
}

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

output webUrl string = 'https://${web.properties.configuration.ingress.fqdn}'
output keyVaultUri string = vault.properties.vaultUri
output storageAccount string = storage.name
output registryServer string = registry.properties.loginServer
output databaseHost string = db.properties.fullyQualifiedDomainName

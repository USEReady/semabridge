// SemaBridge Azure Infrastructure (azd up):
// Container Apps Environment + API + KEDA 0->N Worker + Managed Identity PostgreSQL + Azure OpenAI
param location string = resourceGroup().location
param environmentName string
param imageName string

@description('Administrator login of the control-plane PostgreSQL server.')
param pgAdminLogin string = 'semabridge_admin'

@secure()
@description('Administrator password of the control-plane PostgreSQL server (the app connects with it).')
param pgAdminPassword string

@secure()
@description('Fernet key shared by every API/worker replica (encrypts saved account secrets).')
param encryptionKey string

@secure()
@description('HS256 signing secret for SemaBridge bearer tokens.')
param jwtSecret string

@description('Entra ID app registration (client) ID used by Container Apps EasyAuth.')
param entraClientId string

@secure()
@description('Client secret of the Entra ID app registration used by EasyAuth.')
param entraClientSecret string

@description('Entra ID tenant ID that issues tokens for EasyAuth.')
param entraTenantId string = subscription().tenantId

var prefix = 'sb-${uniqueString(resourceGroup().id, environmentName)}'

// Shared runtime secrets: API and worker must use the same database and vault key.
var sharedSecrets = [
  { name: 'database-url', value: 'postgresql+psycopg2://${uriComponent(pgAdminLogin)}:${uriComponent(pgAdminPassword)}@${pg.properties.fullyQualifiedDomainName}:5432/${pgDb.name}?sslmode=require' }
  { name: 'encryption-key', value: encryptionKey }
  { name: 'jwt-secret', value: jwtSecret }
]
var sharedEnv = [
  { name: 'SEMABRIDGE_DEPLOYMENT_PROFILE', value: 'azure' }
  { name: 'SEMABRIDGE_ENV', value: 'production' }
  { name: 'SEMABRIDGE_DATABASE_URL', secretRef: 'database-url' }
  { name: 'SEMABRIDGE_ENCRYPTION_KEY', secretRef: 'encryption-key' }
  { name: 'SEMABRIDGE_JWT_SECRET', secretRef: 'jwt-secret' }
]

resource uami 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-id'
  location: location
}

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2022-10-01' = {
  name: '${prefix}-logs'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
  }
}

resource cae 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${prefix}-env'
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        sharedKey: logAnalytics.listKeys().primarySharedKey
      }
    }
  }
}

resource pg 'Microsoft.DBforPostgreSQL/flexibleServers@2023-06-01-preview' = {
  name: '${prefix}-pg'
  location: location
  sku: {
    name: 'Standard_B1ms'
    tier: 'Burstable'
  }
  properties: {
    version: '16'
    // The app connects with a SQLAlchemy URL (password auth); Entra auth stays enabled for operators.
    administratorLogin: pgAdminLogin
    administratorLoginPassword: pgAdminPassword
    authConfig: {
      activeDirectoryAuth: 'Enabled'
      passwordAuth: 'Enabled'
    }
    storage: { storageSizeGB: 32 }
  }
}

resource pgDb 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2023-06-01-preview' = {
  parent: pg
  name: 'semabridge'
}

// Container Apps reach the server over its public endpoint (no VNet in this template).
resource pgAllowAzure 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2023-06-01-preview' = {
  parent: pg
  name: 'AllowAzureServices'
  properties: {
    startIpAddress: '0.0.0.0'
    endIpAddress: '0.0.0.0'
  }
}

resource apiApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${prefix}-api'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${uami.id}': {} }
  }
  properties: {
    managedEnvironmentId: cae.id
    configuration: {
      ingress: {
        external: true
        targetPort: 8002
      }
      secrets: concat(sharedSecrets, [
        { name: 'microsoft-provider-authentication-secret', value: entraClientSecret }
      ])
    }
    template: {
      containers: [
        {
          name: 'semabridge-api'
          image: imageName
          args: ['api']
          env: concat(sharedEnv, [
            { name: 'SEMABRIDGE_PLATFORM_AUTH', value: 'true' }
            // Identity headers are only trusted because EasyAuth (authConfigs below) fronts every request.
            { name: 'SEMABRIDGE_TRUST_EASYAUTH', value: 'true' }
          ])
          resources: { cpu: json('1.0'), memory: '2Gi' }
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 6 }
    }
  }
}

resource workerApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${prefix}-worker'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${uami.id}': {} }
  }
  properties: {
    managedEnvironmentId: cae.id
    configuration: {
      secrets: sharedSecrets
    }
    template: {
      containers: [
        {
          name: 'semabridge-worker'
          image: imageName
          args: ['worker']
          env: sharedEnv
          resources: { cpu: json('1.0'), memory: '2Gi' }
        }
      ]
      // At least one worker always polls the queue and runs the stale-run sweeper;
      // no scale rule watches the PostgreSQL queue, so scale-to-zero would strand queued runs.
      scale: { minReplicas: 1, maxReplicas: 8 }
    }
  }
}

// Container Apps EasyAuth: every API request must carry a valid Entra ID session/token.
resource apiAuth 'Microsoft.App/containerApps/authConfigs@2024-03-01' = {
  parent: apiApp
  name: 'current'
  properties: {
    platform: { enabled: true }
    globalValidation: {
      requireAuthentication: true
      unauthenticatedClientAction: 'Return401'
      excludedPaths: [ '/api/health/ready' ]
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          clientId: entraClientId
          clientSecretSettingName: 'microsoft-provider-authentication-secret'
          openIdIssuer: '${environment().authentication.loginEndpoint}${entraTenantId}/v2.0'
        }
        validation: {
          allowedAudiences: [ 'api://${entraClientId}' ]
        }
      }
    }
  }
}

output apiEndpoint string = 'https://${apiApp.properties.configuration.ingress.fqdn}'


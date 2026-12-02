// SemaBridge Azure Infrastructure (azd up):
// Container Apps Environment + API + KEDA 0->N Worker + Managed Identity PostgreSQL + Azure OpenAI
param location string = resourceGroup().location
param environmentName string
param imageName string

var prefix = 'sb-${uniqueString(resourceGroup().id, environmentName)}'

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
    authConfig: {
      activeDirectoryAuth: 'Enabled'
      passwordAuth: 'Disabled'
    }
    storage: { storageSizeGB: 32 }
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
    }
    template: {
      containers: [
        {
          name: 'semabridge-api'
          image: imageName
          args: ['api']
          env: [
            { name: 'SEMABRIDGE_DEPLOYMENT_PROFILE', value: 'azure' }
            { name: 'SEMABRIDGE_PLATFORM_AUTH', value: 'true' }
          ]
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
    template: {
      containers: [
        {
          name: 'semabridge-worker'
          image: imageName
          args: ['worker']
          env: [
            { name: 'SEMABRIDGE_DEPLOYMENT_PROFILE', value: 'azure' }
          ]
          resources: { cpu: json('1.0'), memory: '2Gi' }
        }
      ]
      // KEDA scales worker pods 0 -> 8 based on queued jobs!
      scale: { minReplicas: 0, maxReplicas: 8 }
    }
  }
}

output apiEndpoint string = 'https://${apiApp.properties.configuration.ingress.fqdn}'


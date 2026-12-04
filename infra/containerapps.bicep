// Container Registry + Container Apps environment for the AI module (Ollama embeddings now,
// the Streamlit UI later). Used as a module by core.bicep.
//
// Ollama's ingress is external, not VNet-restricted: the Function App (asrs/embed) is not itself
// in this Container Apps environment, and reaching a truly internal-only app from it would need
// a custom VNet (two subnets: one for this environment, one for the Function App's VNet
// integration) plus a private DNS zone. Ollama only serves embeddings (no sensitive data), so
// that networking build-out is deferred; this can be tightened later with ingress IP
// restrictions if needed.
//
// Bootstrapping note: `ollamaImage` defaults to a public placeholder so the first deploy doesn't
// need an image in the registry yet (which doesn't exist until this same deploy creates it).
// After deploying, build and push the real image with:
//   az acr build --registry <registryName> --image ollama:latest -f app/docker/ollama.Dockerfile app/docker
// then redeploy with `ollamaImage` set to `<registryLoginServer>/ollama:latest` (or
// `az containerapp update --image ...` for a quick one-off update).

param location string = resourceGroup().location
param prefix string = 'fi'

@description('Container Registry name (globally unique, alphanumeric only, no hyphens).')
param registryName string = 'acr${prefix}${take(uniqueString(resourceGroup().id), 8)}'

@description('Ollama container image. Defaults to a public placeholder until the real image is pushed to the registry above.')
param ollamaImage string = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'

param tags object = {
  project: 'flightinsight'
  team: 'team3'
  env: 'dev'
  component: 'ai'
}

var suffix = take(uniqueString(resourceGroup().id), 6)

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-${prefix}-ai-${suffix}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-${prefix}-${suffix}'
  location: location
  tags: tags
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

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: registryName
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: {
    adminUserEnabled: false // pulled with the container app's managed identity, no admin key
  }
}

// Scale to zero when idle: the image bundles the nomic-embed-text model (see
// app/docker/ollama.Dockerfile) so a cold start doesn't also have to download it.
resource ollama 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'ca-${prefix}-ollama'
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: {
    environmentId: environment.id
    configuration: {
      ingress: {
        external: true
        targetPort: 11434
        transport: 'auto'
      }
      registries: [
        {
          server: registry.properties.loginServer
          identity: 'system'
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'ollama'
          image: ollamaImage
          resources: {
            cpu: json('1.0')
            memory: '2Gi'
          }
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 1
      }
    }
  }
}

// AcrPull: Ollama container app -> this registry, without an admin key.
var acrPullRoleId = '7f951dda-4ed3-4680-a7ca-43fe172d538d'

resource ollamaAcrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, ollama.id, acrPullRoleId)
  scope: registry
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
    principalId: ollama.identity.principalId
    principalType: 'ServicePrincipal'
  }
}

output registryName string = registry.name
output registryLoginServer string = registry.properties.loginServer
output environmentName string = environment.name
output ollamaName string = ollama.name
output ollamaFqdn string = ollama.properties.configuration.ingress.fqdn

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
// Bootstrapping note: on a brand new resource group, override `ollamaImage` to a public
// placeholder for the first deploy, since the registry (and this deploy's own default image
// reference) doesn't have a real image in it yet.
// `az acr build` (ACR Tasks) is blocked on this subscription (Azure for Students ->
// TasksOperationsNotAllowed): build and push locally instead (must be linux/amd64 -- Apple
// Silicon Macs need --platform linux/amd64, or the revision fails with an OS/Arch mismatch):
//   docker build --platform linux/amd64 -f app/docker/ollama.Dockerfile -t <registryLoginServer>/ollama:latest app/docker
//   az acr login --name <registryName> && docker push <registryLoginServer>/ollama:latest
// then redeploy (or `az containerapp update --image ...` for a quick one-off update).
//
// Environment mode note: new Container Apps environments on this subscription default to a
// lightweight "Express" mode that -- as of this writing -- cannot authenticate a private
// registry pull at all (neither admin credentials nor managed identity; both fail with
// "BuildFailed: Authentication failed... Provide 'registryCredentials' ... or
// 'managedIdentityClientId'", undocumented). `environmentMode: 'WorkloadProfiles'` below forces
// the non-Express mode, which pulls from ACR normally. This field isn't yet in the stable Bicep
// type for managedEnvironments, hence the 2026-07-01 apiVersion.

param location string = resourceGroup().location
param prefix string = 'fi'

@description('Container Registry name (globally unique, alphanumeric only, no hyphens).')
param registryName string = 'acr${prefix}${take(uniqueString(resourceGroup().id), 8)}'

@description('Ollama container image. Defaults to this same deploy\'s own registry (see the bootstrapping note above) -- the first deploy to a brand new resource group needs this overridden to a public placeholder until the real image has been pushed.')
param ollamaImage string = '${registryName}.azurecr.io/ollama:latest'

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

resource environment 'Microsoft.App/managedEnvironments@2026-07-01' = {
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
    environmentMode: 'WorkloadProfiles'
    workloadProfiles: [
      { name: 'Consumption', workloadProfileType: 'Consumption' }
    ]
  }
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: registryName
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: {
    // Admin credentials, not managed identity: simpler, and this registry only ever holds the
    // one non-sensitive Ollama image (see the environment mode note above for why a registry
    // identity alone wasn't enough on this subscription's default Express environment).
    adminUserEnabled: true
  }
}

// Scale to zero when idle: the image bundles the nomic-embed-text model (see
// app/docker/ollama.Dockerfile) so a cold start doesn't also have to download it.
resource ollama 'Microsoft.App/containerApps@2026-07-01' = {
  name: 'ca-${prefix}-ollama'
  location: location
  tags: tags
  properties: {
    environmentId: environment.id
    configuration: {
      ingress: {
        external: true
        targetPort: 11434
        transport: 'auto'
      }
      secrets: [
        { name: 'acr-password', value: registry.listCredentials().passwords[0].value }
      ]
      registries: [
        {
          server: registry.properties.loginServer
          username: registry.listCredentials().username
          passwordSecretRef: 'acr-password'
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

output registryName string = registry.name
output registryLoginServer string = registry.properties.loginServer
output environmentName string = environment.name
output ollamaName string = ollama.name
output ollamaFqdn string = ollama.properties.configuration.ingress.fqdn

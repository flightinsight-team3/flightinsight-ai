// Container Registry + Container Apps environment for the AI module: Ollama embeddings and the
// Streamlit chat UI. Used as a module by core.bicep.
//
// Ollama's ingress is external, not VNet-restricted or IP-allowlisted: the Function App
// (asrs/embed) and the Streamlit app both have no fixed outbound IP to allow (Flex Consumption
// and Container Apps don't offer one without a VNet), so a real network restriction needs the
// same custom VNet (two subnets plus a private DNS zone) that a fully internal setup would.
// That's deferred; see the "no IP allowlist" row in docs/architecture.md's decisions table for
// why that's an acceptable risk here (the model is baked into the image with no volume, so
// tampering self-heals on the next scale-to-zero).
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

@description('Minimum Ollama replicas. 0 scales to zero when idle (no cost, but the first question after a gap waits about a minute for a cold start); set to 1 before a demo.')
param ollamaMinReplicas int = 0

@description('Streamlit chat app image. Same bootstrapping note as ollamaImage -- the first deploy needs a real image pushed and this overridden to a public placeholder.')
param appImage string = '${registryName}.azurecr.io/flightinsight-app:latest'

@description('Key Vault URI (vault.properties.vaultUri), for the app\'s GOOGLE_API_KEY and the Cosmos Gremlin read-only key. The app\'s managed identity needs Key Vault Secrets User on this vault.')
param keyVaultUri string

@description('Cosmos DB for NoSQL endpoint and database, for the app\'s route/ASRS lookups (managed identity, no key).')
param cosmosNoSqlEndpoint string
param cosmosNoSqlDatabase string = 'flightinsight'

@description('Cosmos DB Gremlin (graph) endpoint, database and graph name, for the app\'s route network tool. The key itself is read from Key Vault (cosmos-graph-key).')
param cosmosGraphEndpoint string
param cosmosGraphDatabase string = 'flightinsight'
param cosmosGraphGraph string = 'route_network'

@description('Azure SQL server FQDN and database, for the app\'s flight lookup and weather tools (managed identity; needs a db_datareader user granted with T-SQL, since Azure SQL has no ARM role assignments -- see docs/azure-cicd-setup.md). The flight data is loaded in flightinsight-dev, not the empty flightinsight (prod) database.')
param sqlServerFqdn string
param sqlDatabase string = 'flightinsight-dev'

@description('Client ID of the single-tenant Entra ID app registration that gates sign-in to the Streamlit app (so only Northeastern accounts can reach it). Empty = no sign-in requirement. The app registration and its client secret (stored in Key Vault as ca-fi-app-auth-secret) are created once by hand -- az ad app create --sign-in-audience AzureADMyOrg -- not by this template, the same way the SQL admin password is external to it.')
param authClientId string = ''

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
    // Pinned explicitly: left out, a redeploy's what-if shows the RP dropping it, since this
    // environment (unlike a plain Consumption-only one) has named workload profiles.
    workloadProfileName: 'Consumption'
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
        minReplicas: ollamaMinReplicas
        maxReplicas: 1
      }
    }
  }
}

// Streamlit chat UI + LangChain agent. Reads Cosmos (NoSQL and Gremlin) and Azure SQL read-only,
// and calls Ollama for question embeddings -- all with its own managed identity, no stored keys
// except the two secrets Azure SQL and Cosmos Gremlin have no managed-identity story for.
resource app 'Microsoft.App/containerApps@2026-07-01' = {
  name: 'ca-${prefix}-app'
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      ingress: {
        external: true
        targetPort: 8501
        transport: 'auto'
      }
      secrets: concat(
        [
          { name: 'acr-password', value: registry.listCredentials().passwords[0].value }
          { name: 'google-api-key', keyVaultUrl: '${keyVaultUri}secrets/google-api-key', identity: 'system' }
          { name: 'cosmos-graph-key', keyVaultUrl: '${keyVaultUri}secrets/cosmos-graph-key', identity: 'system' }
        ],
        !empty(authClientId) ? [
          { name: 'aad-client-secret', keyVaultUrl: '${keyVaultUri}secrets/ca-fi-app-auth-secret', identity: 'system' }
        ] : []
      )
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
          name: 'app'
          image: appImage
          resources: {
            cpu: json('1.0')
            memory: '2Gi'
          }
          env: [
            { name: 'COSMOS_NOSQL_ENDPOINT', value: cosmosNoSqlEndpoint }
            { name: 'COSMOS_NOSQL_DATABASE', value: cosmosNoSqlDatabase }
            { name: 'COSMOS_GREMLIN_ENDPOINT', value: cosmosGraphEndpoint }
            { name: 'COSMOS_GREMLIN_DATABASE', value: cosmosGraphDatabase }
            { name: 'COSMOS_GREMLIN_GRAPH', value: cosmosGraphGraph }
            { name: 'COSMOS_GREMLIN_KEY', secretRef: 'cosmos-graph-key' }
            { name: 'SQL_SERVER', value: sqlServerFqdn }
            { name: 'SQL_DATABASE', value: sqlDatabase }
            { name: 'EMBEDDING_BASE_URL', value: 'https://${ollama.properties.configuration.ingress.fqdn}' }
            { name: 'GOOGLE_API_KEY', secretRef: 'google-api-key' }
            { name: 'GEMINI_MODEL', value: 'gemini-3.5-flash-lite' }
            { name: 'GEMINI_FALLBACK_MODELS', value: 'gemini-3.1-flash-lite' }
          ]
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
}

// Gates sign-in to Northeastern accounts only (the app registration is single-tenant -- see
// authClientId's description). Matches what az containerapp auth microsoft update /
// az containerapp auth update --action RedirectToLoginPage produced by hand.
resource appAuth 'Microsoft.App/containerApps/authConfigs@2026-07-01' = if (!empty(authClientId)) {
  parent: app
  name: 'current'
  properties: {
    platform: { enabled: true }
    globalValidation: {
      unauthenticatedClientAction: 'RedirectToLoginPage'
      redirectToProvider: 'azureactivedirectory'
    }
    identityProviders: {
      azureActiveDirectory: {
        registration: {
          clientId: authClientId
          clientSecretSettingName: 'aad-client-secret'
          openIdIssuer: 'https://login.microsoftonline.com/${subscription().tenantId}/v2.0'
        }
      }
    }
    login: {
      preserveUrlFragmentsForLogins: false
    }
  }
}

output registryName string = registry.name
output registryLoginServer string = registry.properties.loginServer
output environmentName string = environment.name
output ollamaName string = ollama.name
output ollamaFqdn string = ollama.properties.configuration.ingress.fqdn
output appName string = app.name
output appFqdn string = app.properties.configuration.ingress.fqdn
output appPrincipalId string = app.identity.principalId

using '../core.bicep'

param location = 'westus2'

// Azure SQL is restricted in westus2 for this subscription, so it lives in Canada Central.
param sqlLocation = 'canadacentral'

// Both Cosmos DB accounts. Change to 'canadacentral' if westus2 reports no capacity.
param cosmosLocation = 'westus2'

// The password is read from the environment (GitHub secret SQL_ADMIN_PASSWORD), never stored here.
param sqlAdminPassword = readEnvironmentVariable('SQL_ADMIN_PASSWORD')

// Same, from the GitHub secret GOOGLE_API_KEY (the Streamlit app's Gemini key).
param googleApiKey = readEnvironmentVariable('GOOGLE_API_KEY')

// ca-fi-app-auth: a single-tenant (Northeastern-only) Entra ID app registration created by hand
// for the Streamlit app's sign-in gate (see containerapps.bicep's authClientId description).
// Not secret -- it's a client ID, not a credential -- so it's fine to commit.
param authClientId = 'f4a878dc-a88f-4c2c-b8de-f32c14bdc5f3'

// Ollama scales to zero when idle (about a minute of cold start on the first safety-report
// question). Set to 1 before a demo to keep it warm.
param ollamaMinReplicas = 0

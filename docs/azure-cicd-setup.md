# Connecting GitHub Actions to Azure (one-time setup)

GitHub Actions logs in to Azure with **OIDC**: no password or key is stored in GitHub.
The resource group trusts the `core` environment of this repository through a **user-assigned managed identity**.

| Item | Value |
|---|---|
| Subscription | Azure for Students - JinkunZhao (`8d99dfdf-a6d2-4bd6-b2b6-5f4d059d1b47`) |
| Resource group | `rg-flightinsight-core` |
| GitHub environment | `core` |
| Managed identity | `id-github-core` |
| Allowed regions (student policy) | westus2, canadacentral, norwayeast, francecentral, belgiumcentral |
| Regions used | West US 2 for everything except Azure SQL (Canada Central) |

## Part A — in Azure (subscription owner)

1. **Register resource providers** (Subscription → *Settings* → *Resource providers* → Register):
   `Microsoft.Storage`, `Microsoft.Sql`, `Microsoft.DataFactory`, `Microsoft.KeyVault`, `Microsoft.Web`,
   `Microsoft.DocumentDB`, `Microsoft.Insights`, `Microsoft.App`, `Microsoft.ContainerRegistry`,
   `Microsoft.OperationalInsights`. The deployment identity is scoped to the resource group and
   cannot register providers itself.
2. **Managed identity.** *Managed Identities* → Create → resource group `rg-flightinsight-core`,
   region **West US 2**, name `id-github-core`.
3. **Permissions.** Resource group → *Access control (IAM)* → Add role assignment → tab
   **Privileged administrator roles** → Members: *Managed identity* → `id-github-core`:
   - **Contributor**
   - **Role Based Access Control Administrator**, condition: *assign all roles except privileged administrator
     roles* (`core.bicep` grants ADF and Functions data roles on the lake and Key Vault).
4. **Federated credential.** Identity → *Federated credentials* → Add → **GitHub Actions deploying Azure resources**:
   organization `flightinsight-team3` + its numeric ID, repository `flightinsight-ai` + its numeric ID,
   entity **Environment** = `core`, name `github-core`.
   IDs: open `https://api.github.com/orgs/flightinsight-team3` and
   `https://api.github.com/repos/flightinsight-team3/flightinsight-ai` and take the top-level `"id"`.
   The subject becomes `repo:flightinsight-team3@<orgId>/flightinsight-ai@<repoId>:environment:core`
   (GitHub's immutable subject format for repositories created after July 15, 2026).
5. **IDs.** Identity → *Overview* → *JSON View*: `clientId` and `tenantId`. Students can't open the Entra ID page.

## Part B — in GitHub (repository admin)

Repository → *Settings* → *Environments* → `core`.

| Variable | Value |
|---|---|
| `AZURE_CLIENT_ID` | `clientId` of `id-github-core` |
| `AZURE_TENANT_ID` | `tenantId` (Northeastern tenant) |
| `AZURE_SUBSCRIPTION_ID` | `8d99dfdf-a6d2-4bd6-b2b6-5f4d059d1b47` |
| `AZURE_RESOURCE_GROUP` | `rg-flightinsight-core` |
| `SQL_SERVER_NAME` | `sql-fi-ca-wbl5sr` (after the first deployment) |
| `FUNCTION_APP_NAME` | `func-fi-wbl5sr` (after the first deployment) |

| Secret | Value |
|---|---|
| `SQL_ADMIN_PASSWORD` | Strong password; avoid `;` `'` `"` `{` `}` |
| `SQL_CONNECTION_STRING_PROD` | `Server=tcp:sql-fi-ca-wbl5sr.database.windows.net,1433;Database=flightinsight;User ID=fiadmin;Password=<password>;Encrypt=True;Connection Timeout=120;` |
| `SQL_CONNECTION_STRING_DEV` | Same with `Database=flightinsight-dev` |
| `GOOGLE_API_KEY` | Gemini API key for the Streamlit app, from https://aistudio.google.com/apikey; stored in Key Vault as `google-api-key`, never committed |

## Part C — deploy

1. Actions → **Deploy infrastructure** → `core`, *apply* unchecked → check the what-if output.
2. Run again with *apply* checked.
3. Add the post-deployment variables and secrets above.
4. Actions → **Deploy SQL schema** → `dev`; then `prod` (or merge a change under `sql/`).
5. Actions → **Deploy Functions** → Run workflow.

Key Vault holds every connection secret the code needs: `sql-odbc-flightinsight`, `sql-odbc-flightinsight-dev`,
`cosmos-nosql-key` (laptop scripts only), `cosmos-graph-key` (Gremlin has key auth only),
`google-api-key` (the Streamlit app's Gemini key).

## Part D — the Streamlit app's sign-in gate

`ca-fi-app` only lets Northeastern accounts sign in (Azure Container Apps' built-in Entra ID
authentication), through a single-tenant app registration created once by hand -- this isn't in
Bicep because, like the SQL admin password, it's an external credential the template only
references:

```bash
az ad app create --display-name ca-fi-app-auth --sign-in-audience AzureADMyOrg \
  --web-redirect-uris "https://<app fqdn>/.auth/login/aad/callback"
# appId from the output above -> infra/params/core.bicepparam's authClientId (not secret)

az ad app credential reset --id <appId> --display-name ca-fi-app-auth-secret --years 1 \
  --query password -o tsv
# paste the output straight into Key Vault, never into a file or the terminal history:
az keyvault secret set --vault-name kv-fi-wbl5sr --name ca-fi-app-auth-secret --value <paste>

# Required: az ad app create does not enable ID token issuance. Container Apps' sign-in uses the
# hybrid flow (response_type=code+id_token); without this, Entra ID silently drops the id_token
# from the callback and the app's own /.auth/login/aad/callback returns 401 after a successful
# sign-in (no error shown on Microsoft's login page, since the authorization itself succeeds).
OBJ_ID=$(az ad app show --id <appId> --query id -o tsv)
az rest --method PATCH --uri "https://graph.microsoft.com/v1.0/applications/$OBJ_ID" \
  --headers "Content-Type=application/json" \
  --body '{"web":{"implicitGrantSettings":{"enableIdTokenIssuance":true}}}'
```

Rotate the secret the same way (`az ad app credential reset`, then `az keyvault secret set`) before
it expires; the app reads it from Key Vault on every revision start, so no redeploy is needed.

## Troubleshooting

| Error | Cause / fix |
|---|---|
| `MissingSubscriptionRegistration` | Register the provider named in the error (Part A, step 1) |
| `AADSTS70021: No matching federated identity record found` | Subject mismatch; the error shows the subject GitHub sent — add a credential that matches it |
| `AuthorizationFailed ... roleAssignments/write` | `id-github-core` is missing *Role Based Access Control Administrator* |
| `RequestDisallowedByPolicy` | Region not in the allowed list above |
| SQL: `Provisioning is restricted in this region` | Change `sqlLocation` in `infra/params/core.bicepparam` to another allowed region |
| `InvalidResourceLocation ... already exists in location` | A failed resource is left in the old region; delete it (or rename it in `core.bicep`) and redeploy |
| Cosmos: region has no capacity | Change `cosmosLocation` in `infra/params/core.bicepparam` |
| SQL deploy times out on first connection | The serverless DB was paused and is resuming; re-run the job |
| Cloud Shell `AuthorizationFailed` on another subscription ID | Run `az account set --subscription 8d99dfdf-a6d2-4bd6-b2b6-5f4d059d1b47` |

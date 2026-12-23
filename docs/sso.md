# Single sign-on (SSO)

Let people sign in to the farm with an account they already have: Google,
Microsoft (Entra ID), GitHub, Okta, Authentik, Keycloak, or any OpenID
Connect provider.

SSO is **optional and additive**. Username/password logins, access keys,
`farmctl`, the gateway (`:8090`) and companion pairing all keep working
exactly as before. Turning SSO on adds "Sign in with …" buttons under the
password form; turning it off removes them.

## How it works

1. The user clicks **Sign in with Google** (for example).
2. The farm sends them to the provider with a one-time `state`, a PKCE
   challenge, and an OIDC `nonce`.
3. The provider sends them back to
   `https://<farm>/api/auth/sso/<provider-id>/callback`.
4. The farm verifies the provider's signed ID token (issuer, audience,
   expiry, signature against the provider's published keys, nonce), checks
   your sign-in rules, and finds or creates that person's **access key**.
5. The farm issues its normal `farm_session` cookie. From here everything is
   the same as a password login: the key's grants, quotas, Harness storage
   and memory scopes apply.

Each SSO user is identified by *(provider, subject id)*, never by email
address, so a renamed or recycled email cannot take over someone else's key.
SSO users have no farm password; their login row in the vault holds a marker
that can never match a password.

## Set it up (admin)

**Access → Single sign-on**:

1. Click a preset (**Google**, **Microsoft**, **GitHub**, **Okta**,
   **Authentik**, **Keycloak**, or **Other OIDC**).
2. Copy the **Redirect / callback URL** shown on the provider card and
   register it with the provider (steps below).
3. Paste the provider's **Client ID** and **Client secret**. The secret is
   stored encrypted in the vault (`SSO_<ID>_CLIENT_SECRET_ENC`) and is never
   shown again; leave the field blank later to keep it.
4. Decide **who may sign in** and **what they get** (next section).
5. Tick **On** for the provider and **Enabled** for SSO, then **Save single
   sign-on**.
6. Click **Test**: it fetches the provider's discovery document and signing
   keys and shows the exact redirect URI the farm will send.

Set **Public farm URL** when the farm is behind a reverse proxy or is reached
by more than one hostname, so the redirect URI is always the one you
registered (for example `https://farm.example.com`). Providers require an
exact match. Most providers also require HTTPS; see
[reverse-proxy.md](reverse-proxy.md) for putting the farm on 443.

## Who may sign in, and what they get

Every enabled provider must say who is allowed. The farm refuses to save a
provider that would let *any* account in, unless you tick **Allow any
account from this provider** on purpose (sensible only for a private
Authentik/Keycloak realm that already contains only your people).

| Setting | Meaning |
|---|---|
| Allowed email domains | `example.com`: anyone with a verified address there |
| Allowed emails | specific addresses |
| Admin emails | these addresses get an **admin** key |
| Provider group → access group | map provider groups (or GitHub `org` / `org/team`) to farm [access groups](access.md) |
| Admin provider groups | members of these provider groups get an admin key |
| Default access group | group for allowed users who match no mapping |
| Blocked emails | always refused |
| Require verified email | email rules only trust a verified address (turn off for Microsoft, whose ID tokens carry no `email_verified`) |
| Update group/admin on every sign-in | re-applies the mapping each login, so removing someone from a provider group takes effect on their next sign-in |

The user's key gets **no grants of its own**; it inherits everything from its
access group(s). Configure what a group may use in **Access groups** first.
A group used for SSO must set a **models** list (`*` for all models): a key
without one would see every model, so the farm refuses to save such a
mapping, and refuses sign-ins whose mapped group was later deleted or lost
its models list.
An admin can still edit an SSO user's key in the key editor (the SSO link is
kept); with "Update on every sign-in" on, the group and admin flag are reset
from the provider at the next sign-in.

**Removing access:** remove the person at the provider (or from the mapped
group), or add their email to **Blocked emails**. Revoking the key alone is
not enough while the provider still lets them in: their next sign-in would
create a new key.

## Provider notes

**Google** (Google Cloud Console → APIs & Services → Credentials → OAuth
client ID → *Web application*): add the redirect URI under *Authorized
redirect URIs*. Issuer `https://accounts.google.com`. Google does not send
groups; use **Allowed email domains** (Workspace domain) or **Allowed
emails**.

**Microsoft Entra ID** (App registrations → New registration → *Web*
redirect URI): issuer `https://login.microsoftonline.com/<tenant-id>/v2.0`.
Create a client secret under *Certificates & secrets*. For group mapping add
the *groups* claim (Token configuration); Entra sends group **object IDs**,
so map those IDs. Turn **Require verified email** off.

**GitHub** (Settings → Developer settings → OAuth Apps → New): set the
*Authorization callback URL* to the redirect URI. GitHub is OAuth, not OIDC,
so there is no issuer. Map organisations as `my-org` and teams as
`my-org/my-team`; the farm then asks for `read:org`. An org may need to
approve the OAuth app before its membership is visible.

**Okta**: create an *OIDC – Web Application*; issuer
`https://<your-org>.okta.com` (or your custom authorization server). Add a
*groups* claim to the ID token to map groups.

**Authentik**: create an OAuth2/OpenID provider + application; issuer
`https://<authentik>/application/o/<app-slug>`. Groups are in the `groups`
claim when the *profile* scope mapping includes them.

**Keycloak**: create an OpenID Connect client (confidential); issuer
`https://<keycloak>/realms/<realm>`. Add a *Group Membership* mapper named
`groups` to map groups.

If a provider only accepts HTTP Basic client authentication, set **Token
auth** to `basic`.

## Companion apps, TUI and farmctl

Identity providers block sign-in inside embedded web views, so the desktop
and Android companions never sign in with SSO inside the app. Current
companions (they open the farm with `?companion=1&sso=browser`) show the SSO
buttons, open them in the web browser with `next=/companion/sso-done`, and
after sign-in that page turns the browser session into a one-time pairing link
(`/companion/pair?code=…`) the app asks you to confirm. Older companions show a
hint instead: sign in with SSO in a normal browser, then use **User → Pair
companion** to connect the app to your (SSO) key. The Harness TUI and `farmctl` keep using access keys; an SSO
user can copy theirs from **User → My key**.

`farmctl sso status|test --provider ID|enable|disable [--provider ID]`
reports and toggles SSO with an admin key (see [cli.md](cli.md)).

## Lockout safety

Password logins can never be switched off by SSO settings, so a broken
provider configuration cannot lock the admin out: sign in with your password
and fix or disable SSO (`farmctl sso disable` works too).

## API

| Route | Access | Purpose |
|---|---|---|
| `GET /api/auth/sso/providers` | public | enabled providers for the sign-in buttons, plus error texts |
| `GET /api/auth/sso/{id}/start?next=/path` | public | redirect to the provider |
| `GET /api/auth/sso/{id}/callback` | public | provider return; sets `farm_session`, redirects to `next` or `/?sso_error=<code>` |
| `GET /api/auth/sso/config` | admin | settings; secrets reported as `client_secret_set` only |
| `POST /api/auth/sso/config` | admin | validate and save the whole `sso` block (`client_secret` is write-only) |
| `POST /api/auth/sso/{id}/test` | admin | check discovery/signing keys and show the redirect URI |

Error codes: `disabled`, `state`, `provider`, `unreachable`, `token`, `email`,
`not_allowed`, `config`. Details go to the farm log (`farm.sso`), never to
the browser.

## Settings reference

```yaml
sso:
  enabled: true
  public_url: https://farm.example.com
  providers:
    - id: google
      label: Google
      type: oidc                  # oidc | github
      enabled: true
      issuer: https://accounts.google.com
      client_id: 1234.apps.googleusercontent.com
      scopes: ""                  # default "openid email profile"
      token_auth: post            # post | basic
      allowed_domains: [example.com]
      allowed_emails: []
      blocked_emails: []
      admin_emails: [owner@example.com]
      admin_groups: []
      groups_claim: groups
      group_map: {}               # provider group -> access group id
      default_group: users
      require_verified_email: true
      allow_any: false
      sync_on_login: true
```

The client secret is not part of this block; it lives in the vault.

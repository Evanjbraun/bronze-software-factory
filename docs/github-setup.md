# Run the factory on GitHub

The GitHub backend runs entirely on GitHub-hosted runners. Nothing runs on your machine and
there's no server to keep up. Setup takes about 15 minutes.

## 1. Create the factory's GitHub App

The app gives the factory its own identity. Its pull requests trigger your CI, you can
approve them because you didn't author them, and its tokens expire within an hour.

On GitHub: **Settings → Developer settings → GitHub Apps → New GitHub App**.

- **Name**: anything unique, such as `bronze-factory-yourname`. Its bot appears as
  `<name>[bot]`.
- **Homepage URL**: the factory's repository.
- **Webhook**: clear **Active**. The factory doesn't use webhooks.
- **Repository permissions**:

  | Permission | Access | Used to |
  |---|---|---|
  | Actions | Read and write | start and cancel the factory's jobs |
  | Contents | Read and write | push run branches, move pull request branches, merge |
  | Issues | Read and write | keep task records, post results and the report, set labels |
  | Pull requests | Read and write | open pull requests and mark them ready |
  | Metadata | Read-only | required by GitHub |

  Leave **Workflows** unset, so the factory can never push changes to workflow files.
- **Where can this GitHub App be installed**: only on this account.

Create it. Note its **Client ID**, then **Generate a private key**, which downloads a
`.pem` file.

## 2. Install it

On the app's page: **Install App → Only select repositories**. Select the repository the
factory will work in, and the factory's own repository: jobs install the factory from it
while it's private.

## 3. Set variables and secrets on the target repository

```
gh variable set FACTORY_APP_CLIENT_ID --repo OWNER/REPO --body <client id>
gh variable set FACTORY_REPO --repo OWNER/REPO --body <owner>/bronze-software-factory
gh secret set FACTORY_APP_PRIVATE_KEY --repo OWNER/REPO < path/to/key.pem
```

Then the model credential, one of:

- **Your Claude subscription.** Run `claude setup-token`, then
  `gh secret set CLAUDE_CODE_OAUTH_TOKEN --repo OWNER/REPO` and paste the token at its
  prompt. The token is yours: use it only in your own repositories and never share it.
  Anthropic's plan limits assume ordinary individual use.
- **An API key.** Create a key in a Claude Console workspace that has a spend limit, then
  `gh secret set ANTHROPIC_API_KEY --repo OWNER/REPO` and
  `gh variable set FACTORY_MODEL_AUTH --repo OWNER/REPO --body api`.

Optional variables: `FACTORY_REF` pins the factory to a tag or commit (default `main`),
`FACTORY_CLAUDE_CODE_VERSION` pins Claude Code (default `latest`), and any `FACTORY_MAX_*`
limit from the README.

## 4. Add the factory's files

```
factory init --github path/to/repo
```

Fill in `.factory/workflow.yml`: the setup commands, the repository's checks, and the commands
the builder may run. Commit and push.

## 5. Protect the default branch (recommended)

**Settings → Branches**, or rulesets: require a pull request with one approval, dismiss stale
approvals, and require approval of the most recent push. Private repositories need GitHub Pro
or a paid organization plan for this.

GitHub's merge queue isn't available to repositories on personal accounts, so the factory
runs its own: before merging, it checks the approved commit merged into the current default
branch.

## 6. Start a task

Open an issue with the **Factory task** form, then add the `factory:ready` label. The
dispatcher picks it up at once. To nudge it: `gh workflow run "factory dispatch"`.

The factory opens a draft pull request, runs its checks and review, and marks the pull
request ready with a review packet. Approve it, and the factory merges it. The
**Factory report** issue lists what needs you.

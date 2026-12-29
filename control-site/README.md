# Control site

A page behind a sign-in that will replace the GitHub codes people paste into the Tech Info pages. It runs
on Cloudflare. People sign in with a code sent to their email; only this site holds a GitHub code.

So far it has one tool: the title graphics picker. The old picker keeps working next to it.

## Who can do what

| | Look at the title graphics | Pick one | See who did what |
| --- | --- | --- | --- |
| **Crew**: everyone on the sign-in list in Cloudflare | Yes | No | No |
| **Admin**: also named in `ADMIN_EMAILS` | Yes | Yes | Yes |

The groups are `PERMISSIONS` in `src/app.js`. Email addresses are never kept in this public repository.

- **Add someone:** add their address to the sign-in policy. For an admin, also add it to `ADMIN_EMAILS`.
- **Remove someone:** take their address off the policy. If they are signed in, they stay in until that
  sign-in runs out; to end it now, use Zero Trust > Team & Resources > Users > Action > Revoke.
  Also take an admin off `ADMIN_EMAILS`.

## Setting it up (once)

Until steps 2 to 4 are done the site refuses everyone.

1. **Put it on Cloudflare.** In Workers & Pages, create a Worker from this repository. Name it
   `tech-info-control`, set the root directory to `control-site`, and leave the deploy command as it is.
   Turn off builds for other branches. Then, in Settings > Build > Build watch paths, include only
   `control-site/*`, because this repository gets commits all day.
2. **Make the sign-in list.** Turn on Zero Trust (the free plan). Add the "One-time PIN" login method under
   Integrations > Identity providers. Under Access controls > Policies, add a policy with the action Allow
   that includes the email addresses of the crew.
3. **Turn on the sign-in.** Open the Worker's Access tab, choose "Protect this Worker behind Access",
   "All traffic", and the policy from step 2.
4. **Add two secrets** in the Worker's Settings > Variables and Secrets, as type Secret:
   - `ADMIN_EMAILS`: the admins' addresses, separated by commas.
   - `GITHUB_TOKEN`: a new fine-grained GitHub token for `cju-media/Tech-Info` only, with Contents
     "Read and write" and Actions "Read-only". Paste it straight into Cloudflare.

Check it in a private window: a listed address gets in, and one that isn't listed never gets a code.

## How it stays safe

- Every request, pages included, is refused unless Cloudflare Access signed the person in (`ctx.access`). If
  Access is ever switched off, the site locks instead of opening.
- An order must come from this site's own page, and name a service and option that are really on it.
- Each order is written down before it is sent. The list is kept for a year in Cloudflare, not on GitHub.
- The GitHub code never reaches a browser.

## Working on it

`npm test` runs the rules against a pretend GitHub. To click through it, run `npm install`, then
`node dev/fake-github.js` and `npm run dev` in two windows; the sign-in there is pretend and nothing is sent.

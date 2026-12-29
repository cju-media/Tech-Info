# Control service

People open the control pages on the Tech Info site and sign in with Google, instead of pasting a GitHub code:
<https://cju-media.github.io/Tech-Info/control/>

- **The pages** are in `control/`, served by GitHub Pages like the rest of the site.
- **This service** runs on Cloudflare, behind the pages. Nobody visits it. It checks who is signed in and what they may
  do, and is the only place with a GitHub code. GitHub Pages can't do that: everything on it is public.

So far there is one tool, the title graphics picker. The old picker keeps working next to it.

## Who can do what

| | Look at the title graphics | Pick one | See who did what |
| --- | --- | --- | --- |
| **Crew**: named in `CREW_EMAILS` | Yes | No | No |
| **Admin**: named in `ADMIN_EMAILS` | Yes | Yes | Yes |

The groups are `PERMISSIONS` in `src/app.js`. To add or remove someone, change the list in Cloudflare; removing works
at once. Use the address of their Google account, best a Gmail or church Google address. A sign-in lasts 7 days on
that browser, or until "Sign out". Email addresses are never kept in this public repository.

## Setting it up (once)

Until all of this is done the service refuses everyone.

1. **Make a sign-in ID at Google.** In the [Google Cloud console](https://console.cloud.google.com/auth/clients), pick
   or create a project. If asked, fill in the app name and support email, with the audience "External". Create a client of
   the type "Web application", with the authorized JavaScript origin `https://cju-media.github.io` (no path, no redirect
   address). Then, under Audience, press "Publish app", so that people other than test users can sign in.
2. **Give the service its settings.** In Cloudflare, open the `tech-info-control` Worker, then Settings > Variables and
   Secrets (not the ones under Build). Add these with the type Secret, and press Deploy:
   - `GOOGLE_CLIENT_ID`: the client ID from step 1. It ends in `.apps.googleusercontent.com`. The client secret isn't used.
   - `ADMIN_EMAILS`: the admins' addresses, separated by commas.
   - `CREW_EMAILS`: the crew's addresses, separated by commas. Leave it out if there are none.
   - `GITHUB_TOKEN`: a fine-grained GitHub token for `cju-media/Tech-Info` only, with Contents "Read and write" and
     Actions "Read-only". Paste it straight into Cloudflare.
3. **Take the old Cloudflare sign-in off.** In the Worker's Access tab, turn the protection off. It would block the pages.

Cloudflare builds this folder from `main` (root directory `control-site`, build watch path `control-site/*`).

## How it stays safe

- A Google sign-in counts only if Google signed it, for this site, and it hasn't expired. Then the address must be on a list.
- The browser keeps a random session code, not a GitHub code. It works only here, and only for what that person may do.
- An order must come from the church's GitHub Pages site, and name a service and option that are really on the page.
- Each order is written down before it is sent. The list is kept for a year in Cloudflare, not on GitHub.

## Working on it

`npm test` runs the rules. To click through it, run `npm install`, then `node dev/pretend.js` and `npm run dev` in two
windows, and open <http://127.0.0.1:8799/Tech-Info/control/>. Google and GitHub are pretend there, and nothing is sent.

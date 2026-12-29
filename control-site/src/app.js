// The control site's rules: who is asking, what they may do, and what is sent to GitHub.
// Nothing here depends on Cloudflare, so test/ can run it with plain Node.

export const REPO = 'cju-media/Tech-Info';
const STATE_PATH = 'fccla/title_graphics_state.json';
const WORKFLOW = 'title_graphics.yml';
const MAX_BODY = 4096;

// What each group may do. Everyone Cloudflare Access lets in is crew; ADMIN_EMAILS names the admins.
export const PERMISSIONS = {
    crew: ['title-graphics:view'],
    admin: ['title-graphics:view', 'title-graphics:pick', 'activity:view'],
};

class Refused extends Error {
    constructor(status, message) {
        super(message);
        this.status = status;
    }
}

export function roleOf(email, env) {
    const admins = (env.ADMIN_EMAILS || '').toLowerCase().split(/[\s,;]+/).filter(Boolean);
    return admins.includes(email) ? 'admin' : 'crew';
}

// ctx.access exists only on requests that Cloudflare Access let through. If Access is ever
// switched off, it is missing and everyone is refused.
// The email inside the token Access puts on each request it lets through, or null without one.
function tokenEmail(request) {
    const token = request.headers.get('Cf-Access-Jwt-Assertion');
    if (!token) return null;
    try {
        const part = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
        return String(JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(part), c => c.charCodeAt(0)))).email || '').trim().toLowerCase();
    } catch (e) {
        return '';
    }
}

export async function whoIs(request, ctx, env) {
    const identity = ctx.access ? await ctx.access.getIdentity() : null;
    const email = identity && typeof identity.email === 'string' ? identity.email.trim().toLowerCase() : '';
    if (!email) throw new Refused(403, 'Sign in first.');
    // Both come from Access. If they ever name different people, trust neither.
    const named = tokenEmail(request);
    if (named !== null && named !== email) throw new Refused(403, 'Your sign-in didn’t match. Reload the page.');
    const role = roleOf(email, env);
    return { email, role, can: PERMISSIONS[role] };
}

function need(user, permission) {
    if (!user.can.includes(permission)) throw new Refused(403, 'Your sign-in can’t do that. Ask an admin.');
}

function json(data, status = 200) {
    return Response.json(data, { status, headers: { 'Cache-Control': 'no-store' } });
}

export function secured(response) {
    const out = new Response(response.body, response);
    out.headers.set('Content-Security-Policy',
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; " +
        "img-src 'self' https://raw.githubusercontent.com; base-uri 'none'; form-action 'none'; frame-ancestors 'none'");
    out.headers.set('X-Content-Type-Options', 'nosniff');
    out.headers.set('Referrer-Policy', 'no-referrer');
    return out;
}

async function github(env, fetcher, path, options = {}) {
    if (!env.GITHUB_TOKEN) throw new Refused(503, 'This site has no GitHub code yet (GITHUB_TOKEN).');
    let res;
    try {
        res = await fetcher(`${env.GITHUB_API || 'https://api.github.com'}/repos/${REPO}${path}`, {
            method: options.method || 'GET',
            headers: {
                'Accept': options.accept || 'application/vnd.github+json',
                'Authorization': `Bearer ${env.GITHUB_TOKEN}`,
                'User-Agent': 'tech-info-control',
                ...(options.body ? { 'Content-Type': 'application/json' } : {}),
            },
            body: options.body ? JSON.stringify(options.body) : undefined,
        });
    } catch (e) {
        throw new Refused(502, 'GitHub didn’t answer. Try again in a minute.');
    }
    if (res.status === 401 || res.status === 403) {
        throw new Refused(502, `GitHub refused this site’s code (${res.status}). It may have expired.`);
    }
    return res;
}

async function readState(env, fetcher) {
    const res = await github(env, fetcher, `/contents/${STATE_PATH}?ref=main`, { accept: 'application/vnd.github.raw+json' });
    if (res.status === 404) return null;
    if (!res.ok) throw new Refused(502, `GitHub said ${res.status}`);
    return res.json();
}

async function isBusy(env, fetcher) {
    const res = await github(env, fetcher, `/actions/workflows/${WORKFLOW}/runs?per_page=1`);
    if (!res.ok) throw new Refused(502, `GitHub said ${res.status}`);
    const run = ((await res.json()).workflow_runs || [])[0];
    return !!run && run.status !== 'completed';
}

// Another website can't make a signed-in person's browser press a button here.
async function readOrder(request) {
    if (request.headers.get('Origin') !== new URL(request.url).origin) throw new Refused(403, 'That didn’t come from this site.');
    if (!/^application\/json\b/i.test(request.headers.get('Content-Type') || '')) throw new Refused(415, 'Expected JSON.');
    const text = await request.text();
    if (text.length > MAX_BODY) throw new Refused(413, 'That’s too long.');
    try {
        const body = JSON.parse(text);
        if (body && typeof body === 'object' && !Array.isArray(body)) return body;
    } catch (e) { /* refused below */ }
    throw new Refused(400, 'Expected JSON.');
}

// The order must name a service on the page, and one of its options or a color.
export function checkPick(body, state) {
    const builds = state ? (state.builds ? Object.values(state.builds) : state.build ? [state.build] : []) : [];
    const build = builds.find(b => b.week === body.service);
    if (!build) throw new Refused(409, 'That service isn’t on the page any more. Reload and pick again.');
    const isColor = typeof body.pick === 'string' && /^#[0-9A-F]{6}$/.test(body.pick);
    if (!isColor && !(build.options || []).some(o => String(o.n) === body.pick)) {
        throw new Refused(409, 'That option isn’t on the page any more. Reload and pick again.');
    }
    if (typeof body.drive !== 'boolean' || typeof body.replace_hand_edits !== 'boolean') throw new Refused(400, 'Something is missing. Reload and pick again.');
    return { pick: body.pick, service: body.service, replace_hand_edits: body.replace_hand_edits, drive: body.drive };
}

async function pickGraphics(request, env, user, log, fetcher) {
    const body = await readOrder(request);
    const [state, busy] = await Promise.all([readState(env, fetcher), isBusy(env, fetcher)]);
    const order = checkPick(body, state);
    if (busy) throw new Refused(409, 'Studio Mini is already working on the graphics. Try again when it’s done.');
    const what = `Title graphics ${order.service}: ${order.pick.startsWith('#') ? order.pick : 'option ' + order.pick}, ` +
        (order.drive ? 'sent to Drive' : 'iCloud only') + (order.replace_hand_edits ? ', replacing hand edits' : '');
    // Written down before it is sent: nothing happens here without a record of who asked.
    const id = await log.add(user.email, what);
    try {
        const res = await github(env, fetcher, '/dispatches',
            { method: 'POST', body: { event_type: 'title_graphics_pick', client_payload: order } });
        if (!res.ok) throw new Refused(502, `GitHub said ${res.status}`);
    } catch (e) {
        await log.finish(id, `failed: ${e.message}`);
        throw e;
    }
    await log.finish(id, 'sent');
    return json({ ok: true });
}

export async function handle(request, env, ctx, { log, pages = {}, fetcher = fetch } = {}) {
    const { pathname } = new URL(request.url);
    const isApi = pathname.startsWith('/api/');
    try {
        const user = await whoIs(request, ctx, env);
        const route = `${request.method} ${pathname}`;
        if (route === 'GET /api/me') return secured(json(user));
        if (route === 'GET /api/title-graphics') {
            need(user, 'title-graphics:view');
            const [state, busy] = await Promise.all([readState(env, fetcher), isBusy(env, fetcher)]);
            return secured(json({ state, busy }));
        }
        if (route === 'POST /api/title-graphics/pick') {
            need(user, 'title-graphics:pick');
            return secured(await pickGraphics(request, env, user, log, fetcher));
        }
        if (route === 'GET /api/activity') {
            need(user, 'activity:view');
            return secured(json({ entries: await log.latest() }));
        }
        if (request.method === 'GET' && pathname === '/title-graphics') {
            return secured(new Response(null, { status: 302, headers: { 'Location': '/title-graphics/' } }));
        }
        const page = request.method === 'GET' && Object.hasOwn(pages, pathname) ? pages[pathname] : null;
        if (!page) throw new Refused(404, 'Not found.');
        return secured(new Response(page[1], { headers: { 'Content-Type': page[0], 'Cache-Control': 'no-store' } }));
    } catch (e) {
        const status = e instanceof Refused ? e.status : 500;
        const message = e instanceof Refused ? e.message : 'Something went wrong on this site.';
        if (status === 500) console.error(e);
        return secured(isApi ? json({ error: message }, status)
            : new Response(message, { status, headers: { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' } }));
    }
}

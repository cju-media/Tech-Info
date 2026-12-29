// The control service's rules: who may do what, and what is sent to GitHub. The pages are in control/
// on GitHub Pages; this only answers them. Nothing here depends on Cloudflare, so test/ can run it with plain Node.
import { Refused } from './refused.js';
import { endSession, googleEmail, roleOf, sessionEmail, startSession } from './session.js';

export const REPO = 'cju-media/Tech-Info';
const STATE_PATH = 'fccla/title_graphics_state.json';
const WORKFLOW = 'title_graphics.yml';
const MAX_BODY = 4096;

// What each group may do.
export const PERMISSIONS = {
    crew: ['title-graphics:view'],
    admin: ['title-graphics:view', 'title-graphics:pick', 'activity:view'],
};

// The lists are read on every request, so taking someone off one works at once.
async function whoIs(request, env, store) {
    const email = await sessionEmail(request, store);
    if (!email) throw new Refused(401, 'Sign in first.');
    const role = roleOf(email, env);
    if (!role) throw new Refused(401, `${email} isn’t on the list any more. Ask an admin.`);
    return { email, role, can: PERMISSIONS[role] };
}

const siteOf = env => env.SITE_ORIGIN || 'https://cju-media.github.io';

function need(user, permission) {
    if (!user.can.includes(permission)) throw new Refused(403, 'Your sign-in can’t do that. Ask an admin.');
}

function json(data, status = 200) {
    return Response.json(data, { status, headers: { 'Cache-Control': 'no-store' } });
}

// Only the church's GitHub Pages site may read the answers.
function answer(response, env) {
    const out = new Response(response.body, response);
    out.headers.set('Access-Control-Allow-Origin', siteOf(env));
    out.headers.set('Vary', 'Origin');
    out.headers.set('X-Content-Type-Options', 'nosniff');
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

// Orders come only from the pages on GitHub Pages.
async function readOrder(request, env) {
    if (request.headers.get('Origin') !== siteOf(env)) throw new Refused(403, 'That didn’t come from this site.');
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

async function pickGraphics(request, env, user, store, fetcher) {
    const body = await readOrder(request, env);
    const [state, busy] = await Promise.all([readState(env, fetcher), isBusy(env, fetcher)]);
    const order = checkPick(body, state);
    if (busy) throw new Refused(409, 'Studio Mini is already working on the graphics. Try again when it’s done.');
    const what = `Title graphics ${order.service}: ${order.pick.startsWith('#') ? order.pick : 'option ' + order.pick}, ` +
        (order.drive ? 'sent to Drive' : 'iCloud only') + (order.replace_hand_edits ? ', replacing hand edits' : '');
    // Written down before it is sent: nothing happens here without a record of who asked.
    const id = await store.add(user.email, what);
    try {
        const res = await github(env, fetcher, '/dispatches',
            { method: 'POST', body: { event_type: 'title_graphics_pick', client_payload: order } });
        if (!res.ok) throw new Refused(502, `GitHub said ${res.status}`);
    } catch (e) {
        await store.finish(id, `failed: ${e.message}`);
        throw e;
    }
    await store.finish(id, 'sent');
    return json({ ok: true });
}

async function login(request, env, store, fetcher) {
    const { credential } = await readOrder(request, env);
    if (typeof credential !== 'string') throw new Refused(400, 'Expected JSON.');
    const email = await googleEmail(credential, env, fetcher);
    if (!roleOf(email, env)) throw new Refused(403, `${email} isn’t on the list. Ask an admin to add it, or use another Google account.`);
    return json({ session: await startSession(email, store) });
}

export async function handle(request, env, { store, fetcher = fetch }) {
    const route = `${request.method} ${new URL(request.url).pathname}`;
    try {
        if (request.method === 'OPTIONS') {
            return answer(new Response(null, { status: 204, headers: {
                'Access-Control-Allow-Methods': 'GET, POST',
                'Access-Control-Allow-Headers': 'Authorization, Content-Type',
                'Access-Control-Max-Age': '3600',
            } }), env);
        }
        if (route === 'GET /') return Response.redirect(`${siteOf(env)}/Tech-Info/control/`, 302);

        // Without a sign-in: only what the sign-in itself needs.
        if (route === 'GET /api/sign-in') return answer(json({ clientId: env.GOOGLE_CLIENT_ID || null }), env);
        if (route === 'POST /api/login') return answer(await login(request, env, store, fetcher), env);

        const user = await whoIs(request, env, store);
        if (route === 'GET /api/me') return answer(json(user), env);
        if (route === 'POST /api/logout') {
            await endSession(request, store);
            return answer(json({ ok: true }), env);
        }
        if (route === 'GET /api/title-graphics') {
            need(user, 'title-graphics:view');
            const [state, busy] = await Promise.all([readState(env, fetcher), isBusy(env, fetcher)]);
            return answer(json({ state, busy }), env);
        }
        if (route === 'POST /api/title-graphics/pick') {
            need(user, 'title-graphics:pick');
            return answer(await pickGraphics(request, env, user, store, fetcher), env);
        }
        if (route === 'GET /api/activity') {
            need(user, 'activity:view');
            return answer(json({ entries: await store.latest() }), env);
        }
        throw new Refused(404, 'Not found.');
    } catch (e) {
        if (!(e instanceof Refused)) console.error(e);
        return answer(json({ error: e instanceof Refused ? e.message : 'Something went wrong on the control service.' },
            e instanceof Refused ? e.status : 500), env);
    }
}

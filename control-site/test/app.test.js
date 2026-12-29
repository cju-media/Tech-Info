import test from 'node:test';
import assert from 'node:assert/strict';
import { createSign, generateKeyPairSync } from 'node:crypto';
import { handle } from '../src/app.js';

const SERVICE = 'https://service.example', SITE = 'https://cju-media.github.io';
const STATE = { builds: { '1-3-27': { week: '1-3-27', options: [{ n: 1, hex: '#325673' }, { n: 2, hex: '#935914' }] } } };
const GOOD = { pick: '2', service: '1-3-27', replace_hand_edits: false, drive: true };

const google = generateKeyPairSync('rsa', { modulusLength: 2048 });
const stranger = generateKeyPairSync('rsa', { modulusLength: 2048 });
const b64 = value => Buffer.from(JSON.stringify(value)).toString('base64url');
function credential(email, claims = {}, { head = {}, key = google.privateKey } = {}) {
    const text = `${b64({ alg: 'RS256', kid: 'k1', ...head })}.${b64({ iss: 'https://accounts.google.com', aud: 'our-client', email,
        email_verified: true, exp: Date.now() / 1000 + 600, ...claims })}`;
    return `${text}.${createSign('RSA-SHA256').update(text).sign(key).toString('base64url')}`;
}

function setup({ env = {}, runs = [{ status: 'completed' }], dispatch = 204 } = {}) {
    const calls = [], log = [], sessions = new Map();
    const settings = { ADMIN_EMAILS: 'Admin@Example.com, other@example.com', CREW_EMAILS: 'crew@example.com',
                       GOOGLE_CLIENT_ID: 'our-client', GITHUB_TOKEN: 'secret-code', ...env };
    const store = {
        add: async (who, what) => log.push([who, what, 'asked']) - 1,
        finish: async (id, result) => { log[id][2] = result; },
        latest: async () => log.map(([email, what, result]) => ({ at: '', email, what, result })),
        addSession: async (hash, email, until) => { sessions.set(hash, { email, until }); },
        session: async (hash, now) => (sessions.has(hash) && sessions.get(hash).until > now ? sessions.get(hash).email : null),
        endSession: async hash => { sessions.delete(hash); },
    };
    const fetcher = async (url, options) => {
        if (url === 'https://www.googleapis.com/oauth2/v3/certs') {
            return Response.json({ keys: [{ ...google.publicKey.export({ format: 'jwk' }), kid: 'k1' }] });
        }
        calls.push([url, options]);
        if (url.endsWith('/dispatches')) return new Response(null, { status: dispatch });
        if (url.includes('/runs')) return Response.json({ workflow_runs: runs });
        return Response.json(STATE);
    };
    const s = {
        calls, log, sessions, settings,
        send: (path, { session, body, method = body ? 'POST' : 'GET', headers } = {}) => handle(new Request(SERVICE + path, {
            method,
            headers: { ...(session ? { Authorization: `Bearer ${session}` } : {}),
                       ...(headers || (body ? { 'Origin': SITE, 'Content-Type': 'application/json' } : {})) },
            body: body ? (typeof body === 'string' ? body : JSON.stringify(body)) : undefined,
        }), settings, { store, fetcher }),
        login: value => s.send('/api/login', { body: { credential: value } }),
        as: async email => (await (await s.login(credential(email))).json()).session,
        orders: () => calls.filter(([url]) => url.endsWith('/dispatches')),
    };
    return s;
}
const pick = (s, session, body = GOOD, headers) => s.send('/api/title-graphics/pick', { session, body, headers });

test('without a sign-in, nothing is answered', async () => {
    const s = setup();
    for (const session of [undefined, 'nope', 'a'.repeat(64)]) {
        for (const path of ['/api/me', '/api/title-graphics', '/api/activity', '/api/nope']) {
            assert.equal((await s.send(path, { session })).status, 401, path);
        }
        assert.equal((await pick(s, session)).status, 401);
    }
    assert.equal(s.calls.length, 0);
});

test('only real, current Google sign-ins made for this site count', async () => {
    const s = setup();
    const email = 'admin@example.com';
    const unsigned = `${b64({ alg: 'none', kid: 'k1' })}.${credential(email).split('.')[1]}.`;
    const swapped = credential('crew@example.com').split('.').map((part, i) => (i === 1 ? credential(email).split('.')[1] : part)).join('.');
    for (const [name, value] of Object.entries({
        'signed by someone else': credential(email, {}, { key: stranger.privateKey }), unsigned, swapped,
        'another app': credential(email, { aud: 'their-client' }), 'not Google': credential(email, { iss: 'https://evil.example' }),
        expired: credential(email, { exp: Date.now() / 1000 - 1 }), 'no expiry': credential(email, { exp: undefined }),
        unverified: credential(email, { email_verified: false }), 'unknown key': credential(email, {}, { head: { kid: 'k2' } }),
        HS256: credential(email, {}, { head: { alg: 'HS256' } }), junk: 'a.b.c', empty: '',
    })) assert.equal((await s.login(value)).status, 401, name);
    assert.equal((await s.send('/api/login', { body: { credential: 5 } })).status, 400);
    assert.equal(s.sessions.size, 0);
});

test('people on neither list are told so and get no session', async () => {
    const s = setup();
    for (const email of ['who@example.com', 'min@example.com', 'admin@example.com.evil.example']) {
        const res = await s.login(credential(email));
        assert.equal(res.status, 403);
        assert.match((await res.json()).error, /isn’t on the list/);
    }
    assert.equal(s.sessions.size, 0);
});

test('with no lists or no client ID, nobody gets in', async () => {
    const none = setup({ env: { ADMIN_EMAILS: undefined, CREW_EMAILS: undefined } });
    assert.equal((await none.login(credential('admin@example.com'))).status, 403);
    assert.equal((await setup({ env: { GOOGLE_CLIENT_ID: undefined } }).login(credential('admin@example.com', { aud: undefined }))).status, 503);
});

test('an admin pick reaches GitHub as the old page sent it, and is written down', async () => {
    const s = setup();
    assert.equal((await pick(s, await s.as('admin@example.com'))).status, 200);
    const [[url, options]] = s.orders();
    assert.equal(url, 'https://api.github.com/repos/cju-media/Tech-Info/dispatches');
    assert.deepEqual(JSON.parse(options.body), { event_type: 'title_graphics_pick', client_payload: GOOD });
    assert.deepEqual(s.log, [['admin@example.com', 'Title graphics 1-3-27: option 2, sent to Drive', 'sent']]);
});

test('crew can look but not pick or read the log', async () => {
    const s = setup();
    const session = await s.as('crew@example.com');
    assert.equal((await s.send('/api/title-graphics', { session })).status, 200);
    assert.equal((await pick(s, session)).status, 403);
    assert.equal((await s.send('/api/activity', { session })).status, 403);
    assert.equal(s.orders().length, 0);
});

test('taking someone off the list, signing out, and time all end a sign-in', async () => {
    const s = setup();
    const crew = await s.as('crew@example.com');
    s.settings.CREW_EMAILS = '';
    assert.equal((await s.send('/api/me', { session: crew })).status, 401);
    const admin = await s.as('admin@example.com');
    assert.ok(![...s.sessions.keys()].includes(admin), 'the session itself is not stored');
    assert.equal((await s.send('/api/logout', { session: admin, body: {} })).status, 200);
    assert.equal((await s.send('/api/me', { session: admin })).status, 401);
    const old = await s.as('admin@example.com');
    for (const entry of s.sessions.values()) entry.until = Date.now() - 1;
    assert.equal((await s.send('/api/me', { session: old })).status, 401);
});

test('orders from another website are refused, and it can’t read answers', async () => {
    const s = setup();
    const session = await s.as('admin@example.com');
    assert.equal((await pick(s, session, GOOD, { 'Origin': 'https://evil.example', 'Content-Type': 'application/json' })).status, 403);
    assert.equal((await pick(s, session, GOOD, { 'Content-Type': 'application/json' })).status, 403);
    assert.equal((await pick(s, session, GOOD, { 'Origin': SITE, 'Content-Type': 'text/plain' })).status, 415);
    assert.equal(s.orders().length, 0);
    const res = await s.send('/api/me', { session, headers: { 'Origin': 'https://evil.example' } });
    assert.equal(res.headers.get('Access-Control-Allow-Origin'), SITE);
});

test('orders that are not on the page are refused', async () => {
    const s = setup();
    const session = await s.as('admin@example.com');
    for (const [body, status] of [
        [{ ...GOOD, service: '1-10-27' }, 409], [{ ...GOOD, pick: '9' }, 409], [{ ...GOOD, pick: '$(whoami)' }, 409],
        [{ ...GOOD, pick: '#32567' }, 409], [{ ...GOOD, drive: 'false' }, 400], ['[]', 400], ['nope', 400], ['x'.repeat(5000), 413],
    ]) assert.equal((await pick(s, session, body)).status, status, JSON.stringify(body).slice(0, 80));
    assert.equal(s.orders().length, 0);
    assert.equal(s.log.length, 0);
});

test('a color of your own is allowed, and extra fields are dropped', async () => {
    const s = setup();
    assert.equal((await pick(s, await s.as('admin@example.com'), { ...GOOD, pick: '#A1B2C3', drive: false, extra: 'x' })).status, 200);
    assert.deepEqual(JSON.parse(s.orders()[0][1].body).client_payload, { ...GOOD, pick: '#A1B2C3', drive: false });
});

test('no second pick while Studio Mini is working', async () => {
    const s = setup({ runs: [{ status: 'in_progress' }] });
    assert.equal((await pick(s, await s.as('admin@example.com'))).status, 409);
    assert.equal(s.orders().length, 0);
});

test('a refused GitHub code is reported and logged, and never shown', async () => {
    const s = setup({ dispatch: 403 });
    const res = await pick(s, await s.as('admin@example.com'));
    assert.equal(res.status, 502);
    assert.ok(!(await res.text()).includes('secret-code'));
    assert.match(s.log[0][2], /^failed: /);
    const none = setup({ env: { GITHUB_TOKEN: '' } });
    assert.equal((await none.send('/api/title-graphics', { session: await none.as('admin@example.com') })).status, 503);
});

test('the service’s own address leads to the pages', async () => {
    const res = await setup().send('/');
    assert.equal(res.headers.get('Location'), `${SITE}/Tech-Info/control/`);
});

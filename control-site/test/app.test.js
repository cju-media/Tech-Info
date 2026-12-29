import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { handle } from '../src/app.js';

const SITE = 'https://control.example';
const STATE = { builds: { '1-3-27': { week: '1-3-27', options: [{ n: 1, hex: '#325673' }, { n: 2, hex: '#935914' }] } } };
const GOOD = { pick: '2', service: '1-3-27', replace_hand_edits: false, drive: true };

function setup({ email = 'admin@example.com', access = true, env = {}, runs = [{ status: 'completed' }], dispatch = 204 } = {}) {
    const calls = [], log = [];
    return {
        calls, log,
        send: (path, { method = 'GET', body, headers } = {}) => handle(
            new Request(SITE + path, {
                method,
                headers: headers || (body ? { 'Origin': SITE, 'Content-Type': 'application/json' } : {}),
                body: body ? (typeof body === 'string' ? body : JSON.stringify(body)) : undefined,
            }),
            { ADMIN_EMAILS: 'Admin@Example.com, other@example.com', GITHUB_TOKEN: 'secret-code', ...env },
            access ? { access: { getIdentity: async () => (email ? { email } : {}) } } : {},
            {
                pages: { '/': ['text/html', 'page'] },
                log: {
                    add: async (who, what) => log.push([who, what, 'asked']) - 1,
                    finish: async (id, result) => { log[id][2] = result; },
                    latest: async () => log.map(([e, what, result]) => ({ at: '', email: e, what, result })),
                },
                fetcher: async (url, options) => {
                    calls.push([url, options]);
                    if (url.endsWith('/dispatches')) return new Response(null, { status: dispatch });
                    if (url.includes('/runs')) return Response.json({ workflow_runs: runs });
                    return Response.json(STATE);
                },
            }),
    };
}
const orders = s => s.calls.filter(([url]) => url.endsWith('/dispatches'));
const pick = (s, body = GOOD, headers) => s.send('/api/title-graphics/pick', { method: 'POST', body, headers });

test('without a sign-in, nothing is served, pages included', async () => {
    for (const s of [setup({ access: false }), setup({ email: '' })]) {
        for (const path of ['/', '/title-graphics/', '/api/me', '/api/title-graphics', '/api/activity']) {
            assert.equal((await s.send(path)).status, 403, path);
        }
        assert.equal((await pick(s)).status, 403);
        assert.equal(s.calls.length, 0);
    }
});

test('an admin pick reaches GitHub as the old page sent it, and is written down', async () => {
    const s = setup();
    assert.equal((await pick(s)).status, 200);
    const [[url, options]] = orders(s);
    assert.equal(url, 'https://api.github.com/repos/cju-media/Tech-Info/dispatches');
    assert.deepEqual(JSON.parse(options.body), { event_type: 'title_graphics_pick', client_payload: GOOD });
    assert.deepEqual(s.log, [['admin@example.com', 'Title graphics 1-3-27: option 2, sent to Drive', 'sent']]);
});

test('crew can look but not pick or read the log', async () => {
    const s = setup({ email: 'crew@example.com' });
    assert.equal((await s.send('/api/title-graphics')).status, 200);
    assert.equal((await pick(s)).status, 403);
    assert.equal((await s.send('/api/activity')).status, 403);
    assert.equal(orders(s).length, 0);
});

test('with no admin list, nobody is an admin', async () => {
    const s = setup({ env: { ADMIN_EMAILS: undefined } });
    assert.equal((await (await s.send('/api/me')).json()).role, 'crew');
    assert.equal((await pick(s)).status, 403);
});

test('a request whose token names someone else is refused', async () => {
    const token = email => 'x.' + Buffer.from(JSON.stringify({ email })).toString('base64url') + '.x';
    const s = setup();
    const me = value => s.send('/api/me', { headers: { 'Cf-Access-Jwt-Assertion': value } });
    assert.equal((await me(token('Admin@example.com'))).status, 200);
    assert.equal((await me(token('crew@example.com'))).status, 403);
    assert.equal((await me('broken')).status, 403);
});

test('part of an admin address is not an admin', async () => {
    assert.equal((await (await setup({ email: 'min@example.com' }).send('/api/me')).json()).role, 'crew');
});

test('orders from another website are refused', async () => {
    const s = setup();
    assert.equal((await pick(s, GOOD, { 'Origin': 'https://evil.example', 'Content-Type': 'application/json' })).status, 403);
    assert.equal((await pick(s, GOOD, { 'Content-Type': 'application/json' })).status, 403);
    assert.equal((await pick(s, GOOD, { 'Origin': SITE, 'Content-Type': 'text/plain' })).status, 415);
    assert.equal(orders(s).length, 0);
});

test('orders that are not on the page are refused', async () => {
    const s = setup();
    for (const [body, status] of [
        [{ ...GOOD, service: '1-10-27' }, 409], [{ ...GOOD, pick: '9' }, 409], [{ ...GOOD, pick: '$(whoami)' }, 409],
        [{ ...GOOD, pick: '#32567' }, 409], [{ ...GOOD, drive: 'false' }, 400], ['[]', 400], ['nope', 400], ['x'.repeat(5000), 413],
    ]) assert.equal((await pick(s, body)).status, status, JSON.stringify(body).slice(0, 80));
    assert.equal(orders(s).length, 0);
    assert.equal(s.log.length, 0);
});

test('a color of your own is allowed, and extra fields are dropped', async () => {
    const s = setup();
    assert.equal((await pick(s, { ...GOOD, pick: '#A1B2C3', drive: false, extra: 'x' })).status, 200);
    assert.deepEqual(JSON.parse(orders(s)[0][1].body).client_payload, { ...GOOD, pick: '#A1B2C3', drive: false });
});

test('no second pick while Studio Mini is working', async () => {
    const s = setup({ runs: [{ status: 'in_progress' }] });
    assert.equal((await pick(s)).status, 409);
    assert.equal(orders(s).length, 0);
});

test('a refused GitHub code is reported and logged, and never shown', async () => {
    const s = setup({ dispatch: 403 });
    const res = await pick(s);
    assert.equal(res.status, 502);
    assert.ok(!(await res.text()).includes('secret-code'));
    assert.match(s.log[0][2], /^failed: /);
});

test('without a GitHub code the site says so', async () => {
    assert.equal((await setup({ env: { GITHUB_TOKEN: '' } }).send('/api/title-graphics')).status, 503);
});

test('the deployed site never uses Cloudflare assets, which hide the sign-in from the Worker', () => {
    const config = readFileSync(new URL('../wrangler.jsonc', import.meta.url), 'utf8');
    assert.doesNotMatch(config, /"assets"\s*:/);
});

test('unknown addresses and methods', async () => {
    const s = setup();
    assert.equal((await s.send('/api/nope')).status, 404);
    assert.equal((await s.send('/nope')).status, 404);
    assert.equal((await s.send('/constructor')).status, 404);
    assert.equal((await s.send('/api/title-graphics/pick')).status, 404);
    const page = await s.send('/');
    assert.equal(await page.text(), 'page');
    assert.match(page.headers.get('Content-Security-Policy'), /script-src 'self';/);
});

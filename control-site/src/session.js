// Who is signed in. Google says who someone is; the ADMIN_EMAILS and CREW_EMAILS lists say whether they may come in.
import { Refused } from './refused.js';

const CERTS = 'https://www.googleapis.com/oauth2/v3/certs';
const DAYS = 7;
const KEY_LIFE = 3600e3, RETRY = 60e3;

let keys = { from: '', at: 0, list: [] };

const bytes = text => Uint8Array.from(atob(text.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
const parse = part => JSON.parse(new TextDecoder().decode(bytes(part)));
const hex = data => [...new Uint8Array(data)].map(b => b.toString(16).padStart(2, '0')).join('');

const listed = (list, email) => (list || '').toLowerCase().split(/[\s,;]+/).includes(email);

export function roleOf(email, env) {
    if (!email) return null;
    return listed(env.ADMIN_EMAILS, email) ? 'admin' : listed(env.CREW_EMAILS, email) ? 'crew' : null;
}

async function googleKey(kid, env, fetcher, now) {
    const from = env.GOOGLE_CERTS || CERTS;
    const find = () => (keys.from === from ? keys.list.find(k => k.kid === kid) : undefined);
    const age = keys.from === from ? now - keys.at : Infinity;
    if (age > KEY_LIFE || (!find() && age > RETRY)) {          // Google changes its keys now and then
        let res;
        try { res = await fetcher(from); } catch (e) { /* refused below */ }
        if (!res || !res.ok) throw new Refused(502, 'Google didn’t answer. Try again in a minute.');
        keys = { from, at: now, list: (await res.json()).keys };
    }
    return find();
}

// Checks what the Google button returned, and gives back the email address it proves.
export async function googleEmail(credential, env, fetcher, now = Date.now()) {
    if (!env.GOOGLE_CLIENT_ID) throw new Refused(503, 'The sign-in isn’t set up yet (GOOGLE_CLIENT_ID).');
    const bad = () => new Refused(401, 'Google’s sign-in didn’t check out. Try again.');
    let head, claims, signature, parts;
    try {
        parts = credential.split('.');
        if (parts.length !== 3) throw bad();
        [head, claims, signature] = [parse(parts[0]), parse(parts[1]), bytes(parts[2])];
    } catch (e) {
        throw bad();
    }
    if (head.alg !== 'RS256') throw bad();
    const jwk = await googleKey(head.kid, env, fetcher, now);
    if (!jwk) throw bad();
    const algorithm = { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' };
    const key = await crypto.subtle.importKey('jwk', { kty: jwk.kty, n: jwk.n, e: jwk.e }, algorithm, false, ['verify']);
    const signed = await crypto.subtle.verify(algorithm, key, signature, new TextEncoder().encode(`${parts[0]}.${parts[1]}`));
    if (!signed || claims.aud !== env.GOOGLE_CLIENT_ID || !['accounts.google.com', 'https://accounts.google.com'].includes(claims.iss)
        || !(claims.exp * 1000 > now) || claims.email_verified !== true || typeof claims.email !== 'string') throw bad();
    return claims.email.trim().toLowerCase();
}

// Only the hash is kept, so the stored list can't be used to sign in.
const hashOf = async token => hex(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(token)));

export async function startSession(email, store) {
    const token = hex(crypto.getRandomValues(new Uint8Array(32)));
    await store.addSession(await hashOf(token), email, Date.now() + DAYS * 864e5);
    return token;
}

const tokenOf = request => (/^Bearer ([0-9a-f]{64})$/.exec(request.headers.get('Authorization') || '') || [])[1];

export async function sessionEmail(request, store) {
    const token = tokenOf(request);
    return token ? store.session(await hashOf(token), Date.now()) : null;
}

export async function endSession(request, store) {
    const token = tokenOf(request);
    if (token) await store.endSession(await hashOf(token));
}

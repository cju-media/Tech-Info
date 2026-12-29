// The sign-in shared by the control pages. Google's button says who you are; the control service
// (control-site/ in this repository) decides what you may do, and is the only place with a GitHub code.
const SERVICE = 'https://tech-info-control.bnygs5qkws.workers.dev';
const KEY = 'control.session';

const panel = document.getElementById('sign-in');
const content = document.getElementById('content');
const note = document.getElementById('sign-in-note');
let ready = null;                  // runs once someone is signed in

function saved() {
    try { return localStorage.getItem(KEY); } catch (e) { return null; }
}
function save(value) {
    try { value ? localStorage.setItem(KEY, value) : localStorage.removeItem(KEY); } catch (e) { /* private mode */ }
}

async function ask(path, body) {
    const headers = {};
    if (saved()) headers['Authorization'] = `Bearer ${saved()}`;
    if (body) headers['Content-Type'] = 'application/json';
    let res;
    try {
        res = await fetch(SERVICE + path, {
            method: body ? 'POST' : 'GET', cache: 'no-store', headers, body: body ? JSON.stringify(body) : undefined,
        });
    } catch (e) {
        throw new Error('no answer from the control service. Check your connection and try again.');
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw Object.assign(new Error(data.error || `the control service said ${res.status}`), { status: res.status });
    return data;
}

// For the pages: like ask, but a sign-in that ran out brings the button back.
export async function api(path, body) {
    try {
        return await ask(path, body);
    } catch (e) {
        if (e.status === 401) {
            const had = saved();
            save(null);
            showSignIn(had ? e.message.replace('Sign in first.', 'Your sign-in ran out. Sign in again.') : '');
        }
        throw e;
    }
}

function loadGoogle() {
    return new Promise((resolve, reject) => {
        if (window.google && window.google.accounts) return resolve();
        const script = document.createElement('script');
        script.src = 'https://accounts.google.com/gsi/client';
        script.onload = resolve;
        script.onerror = () => reject(new Error('Google’s sign-in button didn’t load. Check your connection, or a content blocker.'));
        document.head.append(script);
    });
}

async function showSignIn(message) {
    content.hidden = true;
    panel.hidden = false;
    note.textContent = message || '';
    try {
        const [{ clientId }] = await Promise.all([ask('/api/sign-in'), loadGoogle()]);
        if (!clientId) throw new Error('The sign-in isn’t set up yet.');
        google.accounts.id.initialize({ client_id: clientId, callback: signIn });
        const button = document.getElementById('google-button');
        button.replaceChildren();
        google.accounts.id.renderButton(button, { theme: 'outline', size: 'large', text: 'signin_with' });
    } catch (e) {
        note.textContent = e.message;
    }
}

async function signIn({ credential }) {
    note.textContent = 'Signing in…';
    try {
        save((await ask('/api/login', { credential })).session);
    } catch (e) {
        note.textContent = e.message;
        return;
    }
    open();
}

function open() {
    panel.hidden = true;
    content.hidden = false;
    ready();
}

export async function signOut() {
    await ask('/api/logout', {}).catch(() => {});
    save(null);
    if (window.google && window.google.accounts) google.accounts.id.disableAutoSelect();
    showSignIn('You’re signed out.');
}

export function whenSignedIn(callback) {
    ready = callback;
    if (saved()) open(); else showSignIn();
}

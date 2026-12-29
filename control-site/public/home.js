const who = document.getElementById('who');

async function get(path) {
    const res = await fetch(path, { cache: 'no-store' });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error);
    return data;
}

async function start() {
    const me = await get('/api/me');
    who.textContent = `Signed in as ${me.email} (${me.role}). `;
    const out = document.createElement('a');
    out.href = '/cdn-cgi/access/logout';
    out.textContent = 'Sign out';
    who.append(out);
    if (!me.can.includes('activity:view')) return;
    const { entries } = await get('/api/activity');
    const list = document.getElementById('entries');
    for (const e of entries) {
        const item = document.createElement('li');
        item.textContent = e.what;
        const small = document.createElement('small');
        const at = new Date(e.at).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
        small.textContent = `${at} · ${e.email} · ${e.result}`;
        item.append(small);
        list.append(item);
    }
    if (!entries.length) list.textContent = 'Nothing yet.';
    document.getElementById('activity').hidden = false;
}

start().catch(() => { who.textContent = 'Couldn’t load this page. Reload it to sign in again.'; });

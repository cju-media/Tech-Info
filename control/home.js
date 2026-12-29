import { api, signOut, whenSignedIn } from './session.js';

const who = document.getElementById('who');

whenSignedIn(async () => {
    who.textContent = 'Loading…';
    document.getElementById('activity').hidden = true;
    try {
        const me = await api('/api/me');
        who.textContent = `Signed in as ${me.email} (${me.role}). `;
        const out = document.createElement('button');
        out.type = 'button';
        out.textContent = 'Sign out';
        out.addEventListener('click', signOut);
        who.append(out);
        if (!me.can.includes('activity:view')) return;
        const { entries } = await api('/api/activity');
        const list = document.getElementById('entries');
        list.replaceChildren();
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
    } catch (e) {
        who.textContent = `Couldn’t load this page: ${e.message}`;
    }
});

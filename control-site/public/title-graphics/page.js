const REPO = 'cju-media/Tech-Info';
const sub = document.getElementById('sub');
const banner = document.getElementById('banner');
const optionsDiv = document.getElementById('options');
const hexInput = document.getElementById('hex');
const replaceBox = document.getElementById('replace');
const servicesNav = document.getElementById('services');
let state = null;
let canPick = false;
let build = null;                  // the service shown (and picked for)
let selected = decodeURIComponent(location.hash.slice(1)) || null;   // its week folder
let poll = null;
let waitingSince = null;           // last_run.at when a pick was sent; the page polls until it changes

// Everything goes through this site. An expired sign-in is redirected away, which fetch reports as an error.
async function api(path, body) {
    let res;
    try {
        res = await fetch(path, {
            method: body ? 'POST' : 'GET',
            cache: 'no-store',
            redirect: 'error',
            headers: body ? { 'Content-Type': 'application/json' } : {},
            body: body ? JSON.stringify(body) : undefined,
        });
    } catch (e) {
        throw new Error('no answer. Check your connection, or reload this page to sign in again.');
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `the site said ${res.status}`);
    return data;
}
function rawUrl(path) {
    return `https://raw.githubusercontent.com/${REPO}/main/${path.split('/').map(encodeURIComponent).join('/')}`;
}
function when(iso) {
    const d = new Date(iso);
    return isNaN(d) ? '' : d.toLocaleString([], { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}
function show(msg, kind) {
    banner.hidden = !msg;
    banner.textContent = msg || '';
    banner.className = 'banner' + (kind ? ' ' + kind : '');
}
function shortLabel(o) {
    return (o.label || '').split(',')[0];
}
function clock(time) {                                  // "17:30" -> "5:30pm"
    const [h, m] = time.split(':').map(Number);
    return `${h % 12 || 12}${m ? ':' + String(m).padStart(2, '0') : ''}${h >= 12 ? 'pm' : 'am'}`;
}
function serviceName(b, long) {
    const d = new Date(b.dateText);
    const day = isNaN(d) ? b.dateText : d.toLocaleDateString([], long ? { weekday: 'long', month: 'long', day: 'numeric' }
                                                                        : { weekday: 'short', month: 'short', day: 'numeric' });
    return day + (b.time ? (long ? ' at ' : ' · ') + clock(b.time) : '');
}
// One build per service, soonest first. An older state has a single "build".
function buildsOf(st) {
    const all = st ? (st.builds ? Object.values(st.builds) : st.build ? [st.build] : []) : [];
    const key = b => [new Date(b.dateText).getTime() || 0, b.time || ''];
    return all.sort((a, b) => key(a)[0] - key(b)[0] || key(a)[1].localeCompare(key(b)[1]));
}

async function refresh() {
    clearTimeout(poll);
    let busy;
    try {
        const [me, now] = await Promise.all([api('/api/me'), api('/api/title-graphics')]);
        canPick = me.can.includes('title-graphics:pick');
        state = now.state;
        busy = now.busy;
    } catch (e) {
        show(`Couldn't load the title graphics: ${e.message}`, 'error');
        if (waitingSince !== null) poll = setTimeout(refresh, 10000);
        return;
    }
    document.getElementById('more').hidden = !canPick;
    const last = state && state.last_run;
    if (waitingSince !== null && last && last.at !== waitingSince) waitingSince = null;   // the pick was answered
    render(busy);
    if (busy || waitingSince !== null) poll = setTimeout(refresh, 10000);
}

function render(busy) {
    const builds = buildsOf(state);
    const last = state && state.last_run;
    // the service in the link (#12-24-26 530pm), else the first one not picked yet, else the first
    build = builds.find(b => b.week === selected) || builds.find(b => !b.pick) || builds[0] || null;
    optionsDiv.replaceChildren();
    servicesNav.replaceChildren();
    servicesNav.hidden = builds.length < 2;
    for (const b of builds) {
        const tab = document.createElement('button');
        tab.type = 'button';
        tab.className = b === build ? 'on' : '';
        tab.textContent = serviceName(b, false);
        tab.setAttribute('aria-pressed', b === build ? 'true' : 'false');
        if (!b.pick) {
            const dot = document.createElement('span');
            dot.className = 'todo';
            dot.title = 'Not picked yet';
            tab.append(dot);
        }
        tab.addEventListener('click', () => {
            selected = b.week;
            history.replaceState(null, '', '#' + encodeURIComponent(b.week));
            render(busy);
        });
        servicesNav.append(tab);
    }
    if (!build) {
        sub.textContent = '';
        show(busy ? 'Studio Mini is building the options…' : 'Nothing built yet. Upload the OW on the upload dashboard.');
        return;
    }
    const onlyService = build.both === false;
    sub.textContent = [serviceName(build, true)].concat(build.heading || [build.series, build.seriesName, build.title],
        onlyService ? ['Worship Service graphic only'] : [build.preacher]).filter(Boolean).join(' · ');

    const lines = [];
    if (busy || waitingSince !== null) lines.push('Studio Mini is working on it… this page updates by itself.');
    if (build.pick) {
        const drive = { sent: 'Sent to Drive for the livestream.', waiting: 'Drive gets it early in that week.',
                        'not sent': 'Not sent to Drive (too late); upload by hand if needed.',
                        held: 'Not sent to Drive: edit it in iCloud, then upload the JPGs on the upload dashboard (they replace the thumbnails in Drive and on the livestream).'
                      }[build.pick.drive] || '';
        lines.push(`In use: ${build.pick.hex}${build.pick.label ? ' (' + build.pick.label.split(',')[0] + ')' : ''}, picked ${when(build.pick.at)}. ${drive}`);
    } else if (!canPick) {
        lines.push('Not picked yet. An admin picks the version to use.');
    } else {
        lines.push('Pick the version to use. It goes into the iCloud week folder and to Drive for the livestream. ' +
                   'To edit it first, use "Don\'t send to Drive" and upload your edited JPGs on the upload dashboard' +
                   (onlyService ? ` (Worship Service thumbnail, with the date${build.time ? ' and ' + clock(build.time) : ''} set).` : '.'));
        if (build.previous_pick) lines.push(`The OW changed after you picked ${build.previous_pick.hex}; pick again.`);
    }
    const lastBad = last && (last.status === 'failed' || last.status === 'skipped');
    if ((lastBad || (last && last.status === 'unchanged')) && !busy) lines.push(last.message);
    // A pick refused because the week was made or edited by hand: show the checkbox that allows it.
    if (lastBad && /by hand/.test(last.message)) document.getElementById('more').open = true;
    show(lines.join('\n'), last && last.status === 'failed' && !busy ? 'error' : build.pick && !busy ? 'ok' : '');

    for (const o of build.options || []) {
        const picked = build.pick && build.pick.n === o.n;
        const held = picked && build.pick.drive === 'held';
        const card = document.createElement('section');
        card.className = 'option' + (picked ? ' picked' : '');
        const head = document.createElement('header');
        const dot = document.createElement('span');
        dot.className = 'dot';
        dot.style.background = o.hex;
        const name = document.createElement('strong');
        name.textContent = `${o.n} · ${shortLabel(o) || 'color'}`;
        const code = document.createElement('code');
        code.textContent = o.hex;
        head.append(dot, name, code);
        if (picked) {
            const tag = document.createElement('span');
            tag.className = 'tag';
            tag.textContent = held ? 'In use · not in Drive' : 'In use';
            head.append(tag);
        }
        const shots = document.createElement('div');
        shots.className = 'shots';
        for (const [key, alt] of [['service', 'Service Title'], ['sermon', 'Sermon Title']]) {
            if (!o[key]) continue;
            const img = document.createElement('img');
            img.src = rawUrl(o[key]);
            img.alt = `${alt}, option ${o.n} (${o.hex})`;
            img.loading = 'lazy';
            shots.append(img);
        }
        card.append(head, shots);
        if (o.problems && o.problems.length) {
            const p = document.createElement('p');
            p.className = 'problems';
            p.textContent = 'Check: ' + o.problems.join('; ');
            card.append(p);
        }
        const working = busy || waitingSince !== null;
        const what = `option ${o.n} (${o.hex} ${shortLabel(o)}) for ${serviceName(build, true)}`;
        const actions = document.createElement('div');
        actions.className = 'actions';
        const use = document.createElement('button');
        use.type = 'button';
        use.className = 'btn';
        // A version kept out of Drive can still be sent as it is.
        use.textContent = held ? 'Send it to Drive' : picked ? 'In use' : 'Use this one';
        use.disabled = (picked && !held) || working;
        use.addEventListener('click', () => pick(String(o.n), what, true));
        actions.append(use);
        if (!picked) {
            const hold = document.createElement('button');
            hold.type = 'button';
            hold.className = 'btn secondary';
            hold.textContent = "Use, don't send to Drive";
            hold.title = 'Save it to the iCloud week folder only, to edit it before uploading it on the upload dashboard';
            hold.disabled = working;
            hold.addEventListener('click', () => pick(String(o.n), what, false));
            actions.append(hold);
        }
        if (canPick) card.append(actions);
        optionsDiv.append(card);
    }
}

// send false: iCloud only (the "don't send to Drive" buttons).
async function pick(value, description, send) {
    const replace = replaceBox.checked;
    const question = (send
        ? `Use ${description}? It goes into the iCloud week folder and to Drive for the livestream.`
        : `Use ${description} without sending it to Drive? It goes into the iCloud week folder only. ` +
          'Edit it there, then upload the JPGs on the upload dashboard; they replace the thumbnails in Drive and on the livestream.') +
        (replace ? '\n\nGraphics in iCloud that were made or edited by hand will be replaced.' : '');
    if (!confirm(question)) return;
    try {
        await api('/api/title-graphics/pick', { pick: value, service: build.week, replace_hand_edits: replace, drive: send });
    } catch (e) {
        show(`Couldn't send the pick: ${e.message}`, 'error');
        return;
    }
    waitingSince = state && state.last_run ? state.last_run.at : '';
    render(true);
    poll = setTimeout(refresh, 8000);
}

function pickCustom(send) {
    const hex = hexInput.value.trim().toUpperCase().replace(/^([0-9A-F]{6})$/, '#$1');
    if (!/^#[0-9A-F]{6}$/.test(hex)) {
        show('Type a color like #325673.', 'error');
        return;
    }
    if (!build) return;
    pick(hex, `${hex} for ${serviceName(build, true)} (Studio Mini builds it first, about a minute more)`, send);
}
document.getElementById('custom').addEventListener('click', () => pickCustom(true));
document.getElementById('custom-hold').addEventListener('click', () => pickCustom(false));

refresh();

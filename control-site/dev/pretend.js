// Plays GitHub, Google and GitHub Pages for `npm run dev`. Then open http://127.0.0.1:8799/Tech-Info/control/
// The pretend Google button signs in as whoever you type. Orders are printed, nothing is sent.
import { createServer } from 'node:http';
import { createSign, generateKeyPairSync } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { extname, normalize } from 'node:path';

const root = new URL('../../', import.meta.url).pathname;
const { privateKey, publicKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
const b64 = value => Buffer.from(JSON.stringify(value)).toString('base64url');
function credential(email) {
    const text = `${b64({ alg: 'RS256', kid: 'pretend' })}.${b64({ iss: 'https://accounts.google.com', aud: 'pretend-client',
        email, email_verified: true, exp: Math.floor(Date.now() / 1000) + 3600 })}`;
    return `${text}.${createSign('RSA-SHA256').update(text).sign(privateKey).toString('base64url')}`;
}
const BUTTON = `window.google = { accounts: { id: {
    initialize(o) { this.o = o; }, disableAutoSelect() {},
    renderButton(where) {
        where.innerHTML = '<input id="pretend-email" value="admin@example.com"><button id="pretend-google">Pretend Google</button>';
        document.getElementById('pretend-google').onclick = async () =>
            this.o.callback({ credential: await (await fetch('/credential?' + document.getElementById('pretend-email').value)).text() });
    },
} } };`;
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.jpg': 'image/jpeg' };

createServer((req, res) => {
    let body = '';
    req.on('data', d => { body += d; });
    req.on('end', () => {
        const { pathname, search } = new URL(req.url, 'http://x');
        if (req.method === 'POST' && pathname.endsWith('/dispatches')) {
            console.log('ORDER', body);
            return res.writeHead(204).end();
        }
        if (pathname === '/certs') return res.end(JSON.stringify({ keys: [{ ...publicKey.export({ format: 'jwk' }), kid: 'pretend' }] }));
        if (pathname === '/credential') return res.end(credential(search.slice(1)));
        if (pathname === '/gsi.js') return res.writeHead(200, { 'Content-Type': TYPES['.js'] }).end(BUTTON);
        if (pathname.includes('/contents/')) return res.end(readFileSync(root + 'fccla/title_graphics_state.json'));
        if (pathname.includes('/runs')) return res.end('{"workflow_runs":[{"status":"completed"}]}');
        const path = normalize(decodeURIComponent(pathname)).replace(/^\/Tech-Info\//, '').replace(/(^|\/)$/, '$1index.html');
        if (!/^(control|fccla\/status)\//.test(path)) return res.writeHead(404).end();
        try {
            let data = readFileSync(root + path);
            if (!path.endsWith('.jpg')) {
                data = String(data).replaceAll('https://accounts.google.com/gsi/client', 'http://127.0.0.1:8799/gsi.js')
                    .replaceAll('https://tech-info-control.bnygs5qkws.workers.dev', 'http://127.0.0.1:8787')
                    .replaceAll('https://raw.githubusercontent.com/${REPO}/main', '/Tech-Info');
            }
            res.writeHead(200, { 'Content-Type': TYPES[extname(path)] || 'application/octet-stream' }).end(data);
        } catch (e) { res.writeHead(404).end(); }
    });
}).listen(8799, '127.0.0.1');

// A pretend GitHub for `npm run dev`: node dev/fake-github.js. Orders are printed, nothing is sent.
import { createServer } from 'node:http';
import { readFileSync } from 'node:fs';

const state = JSON.parse(readFileSync(new URL('../../fccla/title_graphics_state.json', import.meta.url)));
createServer((req, res) => {
    let body = '';
    req.on('data', d => { body += d; });
    req.on('end', () => {
        if (req.method === 'POST' && req.url.endsWith('/dispatches')) {
            console.log('ORDER', body);
            res.writeHead(204).end();
        } else if (req.url.includes('/contents/')) res.end(JSON.stringify(state));
        else if (req.url.includes('/runs')) res.end(JSON.stringify({ workflow_runs: [{ status: 'completed' }] }));
        else res.writeHead(404).end('{}');
    });
}).listen(8799, '127.0.0.1');

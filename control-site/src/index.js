import { DurableObject } from 'cloudflare:workers';
import { handle } from './app.js';

// Who is signed in, and who did what (kept for a year). It lives in Cloudflare, not in the public repository.
export class ActivityLog extends DurableObject {
    constructor(ctx, env) {
        super(ctx, env);
        this.sql = ctx.storage.sql;
        this.sql.exec('CREATE TABLE IF NOT EXISTS activity (id INTEGER PRIMARY KEY, at TEXT, email TEXT, what TEXT, result TEXT)');
        this.sql.exec('CREATE TABLE IF NOT EXISTS sessions (hash TEXT PRIMARY KEY, email TEXT, until INTEGER)');
    }
    add(email, what) {
        this.sql.exec('DELETE FROM activity WHERE at < ?', new Date(Date.now() - 365 * 864e5).toISOString());
        return this.sql.exec('INSERT INTO activity (at, email, what, result) VALUES (?, ?, ?, ?) RETURNING id',
            new Date().toISOString(), email, what, 'asked').one().id;
    }
    finish(id, result) {
        this.sql.exec('UPDATE activity SET result = ? WHERE id = ?', result, id);
    }
    addSession(hash, email, until) {
        this.sql.exec('DELETE FROM sessions WHERE until < ?', Date.now());
        this.sql.exec('INSERT INTO sessions (hash, email, until) VALUES (?, ?, ?)', hash, email, until);
    }
    session(hash, now) {
        const [row] = this.sql.exec('SELECT email FROM sessions WHERE hash = ? AND until > ?', hash, now).toArray();
        return row ? row.email : null;
    }
    endSession(hash) {
        this.sql.exec('DELETE FROM sessions WHERE hash = ?', hash);
    }
    latest() {
        return this.sql.exec('SELECT at, email, what, result FROM activity ORDER BY id DESC LIMIT 100').toArray();
    }
}

export default {
    fetch(request, env) {
        return handle(request, env, { store: env.ACTIVITY.get(env.ACTIVITY.idFromName('all')) });
    },
};

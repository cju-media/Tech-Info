// Switches the Sanctuary Monitor ATEM (an ATEM Mini) to the program feed while
// the worship stream is live, and back to the balcony camera when it ends.
//
// The OSC server calls streamWentLive() / streamEnded() on the transitions it
// already detects from the YouTube API. Only those transitions send a switch,
// so anyone changing the monitor by hand mid-service is never overridden.
//
// The ATEM is reached by its Bonjour name, resolved to an IP on every
// (re)connect so a new DHCP lease doesn't strand the server. A switch asked for
// while the ATEM is unreachable is remembered and sent once it connects.

const dns = require("dns").promises;

const DEFAULTS = {
    atemHost: "ATEM-AVA-7c2e0d0cc256.local", // "Sanctuary Monitor ATEM"
    atemFallbackIp: "192.168.112.31",        // used if the Bonjour name won't resolve
    atemLiveInput: 2,  // PROG
    atemIdleInput: 1,  // BALC (Camera 1)
    atemAutoSwitch: true,
};

const RECONNECT_CHECK_MS = 30000;

class AtemMonitor {
    constructor(options = {}) {
        this.AtemClass = options.AtemClass || require("atem-connection").Atem;
        this.lookup = options.lookup || ((host) => dns.lookup(host, { family: 4 }).then(r => r.address));
        this.log = options.log || console;
        this.onChange = options.onChange || (() => {});

        this.host = DEFAULTS.atemHost;
        this.fallbackIp = DEFAULTS.atemFallbackIp;
        this.liveInput = DEFAULTS.atemLiveInput;
        this.idleInput = DEFAULTS.atemIdleInput;
        this.enabled = DEFAULTS.atemAutoSwitch;

        this.atem = null;
        this.address = null;
        this.connected = false;
        this.pendingInput = null;
        this.lastError = null;
        this._connecting = null;
        this._timer = null;
    }

    configure(cfg = {}) {
        if (cfg.atemHost !== undefined) this.host = String(cfg.atemHost).trim();
        if (cfg.atemFallbackIp !== undefined) this.fallbackIp = String(cfg.atemFallbackIp).trim();
        if (cfg.atemLiveInput !== undefined && !isNaN(cfg.atemLiveInput)) this.liveInput = parseInt(cfg.atemLiveInput);
        if (cfg.atemIdleInput !== undefined && !isNaN(cfg.atemIdleInput)) this.idleInput = parseInt(cfg.atemIdleInput);
        if (cfg.atemAutoSwitch !== undefined) this.enabled = !!cfg.atemAutoSwitch;
    }

    toConfig() {
        return {
            atemHost: this.host,
            atemFallbackIp: this.fallbackIp,
            atemLiveInput: this.liveInput,
            atemIdleInput: this.idleInput,
            atemAutoSwitch: this.enabled,
        };
    }

    status() {
        const me = this.connected ? this.atem?.state?.video?.mixEffects?.[0] : null;
        return {
            ...this.toConfig(),
            atemConnected: this.connected,
            atemAddress: this.address,
            atemProgramInput: me ? me.programInput : null,
            atemPendingInput: this.pendingInput,
            atemError: this.lastError,
        };
    }

    // Keeps a connection open and retries when it drops or the host was unreachable.
    start() {
        if (!this.host) return;
        this.connect().catch(() => {});
        if (!this._timer) {
            this._timer = setInterval(() => {
                if (!this.connected) this.connect().catch(() => {});
            }, RECONNECT_CHECK_MS);
            if (this._timer.unref) this._timer.unref();
        }
    }

    async stop() {
        if (this._timer) clearInterval(this._timer);
        this._timer = null;
        await this._teardown();
    }

    // Reconnect to a new host (e.g. after the address is changed in Settings).
    async restart() {
        await this._teardown();
        this.start();
    }

    async connect() {
        if (this.connected || this._connecting) return this._connecting;
        this._connecting = (async () => {
            try {
                let address;
                try {
                    address = await this.lookup(this.host);
                } catch (e) {
                    if (!this.fallbackIp) throw e;
                    this.log.error(`ATEM: cannot resolve ${this.host} (${e.message || e}); using ${this.fallbackIp}.`);
                    address = this.fallbackIp;
                }
                if (this.atem && address === this.address) return; // library is still retrying this address
                await this._teardown();
                this.address = address;
                this.atem = this._createAtem();
                await this.atem.connect(address);
            } catch (e) {
                this.lastError = `Cannot reach ${this.host}: ${e.message || e}`;
                this.log.error(`ATEM: ${this.lastError}`);
                this.onChange();
                throw e;
            } finally {
                this._connecting = null;
            }
        })();
        return this._connecting;
    }

    _createAtem() {
        const atem = new this.AtemClass();
        atem.on("error", (e) => this.log.error("ATEM error:", e));
        atem.on("connected", () => {
            this.connected = true;
            this.lastError = null;
            this.log.log(`ATEM connected (${this.host} at ${this.address})`);
            this.onChange();
            if (this.pendingInput !== null) this._send(this.pendingInput).catch(() => {});
        });
        atem.on("disconnected", () => {
            if (this.connected) this.log.log("ATEM disconnected");
            this.connected = false;
            this.onChange();
        });
        return atem;
    }

    async _teardown() {
        const atem = this.atem;
        this.atem = null;
        this.connected = false;
        if (atem) {
            atem.removeAllListeners();
            try { await atem.disconnect(); } catch (e) {}
            try { await atem.destroy(); } catch (e) {}
        }
    }

    streamWentLive() {
        return this.switchTo(this.liveInput, "stream went live");
    }

    streamEnded() {
        return this.switchTo(this.idleInput, "stream ended");
    }

    // force: send even with auto-switch off (the manual test buttons in Settings).
    async switchTo(input, reason, { force = false } = {}) {
        if ((!this.enabled && !force) || !this.host) return false;
        this.log.log(`ATEM: ${reason}, switching program to input ${input}.`);
        this.pendingInput = input;
        if (!this.connected) {
            this.log.log("ATEM: not connected yet; will switch as soon as it connects.");
            this.start();
            this.onChange();
            return false;
        }
        return this._send(input);
    }

    async _send(input) {
        try {
            await this.atem.changeProgramInput(input);
            if (this.pendingInput === input) this.pendingInput = null;
            this.lastError = null;
            this.log.log(`ATEM: program is now input ${input}.`);
            return true;
        } catch (e) {
            this.lastError = `Switch to input ${input} failed: ${e.message || e}`;
            this.log.error(`ATEM: ${this.lastError}`);
            return false;
        } finally {
            this.onChange();
        }
    }
}

module.exports = { AtemMonitor, DEFAULTS };

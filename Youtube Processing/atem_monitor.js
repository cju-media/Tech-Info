// The two ATEMs behind the Sanctuary Monitor switch:
//
//   StreamingAtem  the main ATEM. Only read, to know whether it is streaming.
//   AtemMonitor    the Sanctuary Monitor ATEM (an ATEM Mini). Switched to the
//                  program feed while live, back to the balcony camera after.
//
// monitor_rule.js decides when. Only a start or an end sends a switch, so anyone
// changing the monitor by hand mid-service is never overridden.
//
// An ATEM can be reached by its Bonjour name, resolved to an IP on every
// (re)connect so a new DHCP lease doesn't strand the server. A switch asked for
// while the monitor is unreachable is remembered and sent once it connects.

const dns = require("dns").promises;

const DEFAULTS = {
    atemHost: "ATEM-AVA-7c2e0d0cc256.local", // "Sanctuary Monitor ATEM"
    atemFallbackIp: "192.168.112.31",        // used if the Bonjour name won't resolve
    atemLiveInput: 2,  // PROG
    atemIdleInput: 1,  // BALC (Camera 1)
    atemAutoSwitch: true,
    streamAtemHost: "192.168.112.23",        // the main ATEM, which streams
};

// The ATEM's streaming states. In between (connecting, stopping) nothing changes,
// so a brief network drop mid-stream doesn't flip the monitor.
const STREAM_IDLE = 1;
const STREAM_ON_AIR = 4;

const RECONNECT_CHECK_MS = 30000;

// Keeps a connection to one ATEM open.
class AtemLink {
    constructor(options = {}) {
        this.AtemClass = options.AtemClass || require("atem-connection").Atem;
        this.lookup = options.lookup || ((host) => dns.lookup(host, { family: 4 }).then(r => r.address));
        this.log = options.log || console;
        this.onChange = options.onChange || (() => {});

        this.name = "ATEM";
        this.host = "";
        this.fallbackIp = "";

        this.atem = null;
        this.address = null;
        this.connected = false;
        this.lastError = null;
        this._connecting = null;
        this._timer = null;
    }

    // For subclasses.
    _onConnected() {}
    _onState() {}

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
                    this.log.error(`${this.name}: cannot resolve ${this.host} (${e.message || e}); using ${this.fallbackIp}.`);
                    address = this.fallbackIp;
                }
                if (this.atem && address === this.address) return; // library is still retrying this address
                await this._teardown();
                this.address = address;
                this.atem = this._createAtem();
                await this.atem.connect(address);
            } catch (e) {
                this.lastError = `Cannot reach ${this.host}: ${e.message || e}`;
                this.log.error(`${this.name}: ${this.lastError}`);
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
        atem.on("error", (e) => this.log.error(`${this.name} error:`, e));
        atem.on("connected", () => {
            this.connected = true;
            this.lastError = null;
            this.log.log(`${this.name} connected (${this.host} at ${this.address})`);
            this.onChange();
            this._onConnected();
        });
        atem.on("disconnected", () => {
            if (this.connected) this.log.log(`${this.name} disconnected`);
            this.connected = false;
            this.onChange();
        });
        atem.on("stateChanged", () => this._onState());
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
}

class AtemMonitor extends AtemLink {
    constructor(options = {}) {
        super(options);
        this.name = "Monitor ATEM";
        this.host = DEFAULTS.atemHost;
        this.fallbackIp = DEFAULTS.atemFallbackIp;
        this.liveInput = DEFAULTS.atemLiveInput;
        this.idleInput = DEFAULTS.atemIdleInput;
        this.enabled = DEFAULTS.atemAutoSwitch;
        this.pendingInput = null;
    }

    configure(cfg = {}) {
        if (cfg.atemHost !== undefined) this.host = String(cfg.atemHost).trim();
        if (cfg.atemFallbackIp !== undefined) this.fallbackIp = String(cfg.atemFallbackIp).trim();
        if (!isNaN(parseInt(cfg.atemLiveInput))) this.liveInput = parseInt(cfg.atemLiveInput);
        if (!isNaN(parseInt(cfg.atemIdleInput))) this.idleInput = parseInt(cfg.atemIdleInput);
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

    _onConnected() {
        if (this.pendingInput !== null) this._send(this.pendingInput).catch(() => {});
    }

    streamWentLive(reason = "stream went live") {
        return this.switchTo(this.liveInput, reason);
    }

    streamEnded(reason = "stream ended") {
        return this.switchTo(this.idleInput, reason);
    }

    // force: send even with auto-switch off (the manual test buttons in Settings).
    async switchTo(input, reason, { force = false } = {}) {
        if ((!this.enabled && !force) || !this.host) return false;
        this.log.log(`${this.name}: ${reason}, switching program to input ${input}.`);
        this.pendingInput = input;
        if (!this.connected) {
            this.log.log(`${this.name}: not connected yet; will switch as soon as it connects.`);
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
            this.log.log(`${this.name}: program is now input ${input}.`);
            return true;
        } catch (e) {
            this.lastError = `Switch to input ${input} failed: ${e.message || e}`;
            this.log.error(`${this.name}: ${this.lastError}`);
            return false;
        } finally {
            this.onChange();
        }
    }
}

// Reads whether the main ATEM is streaming. Never sends it anything.
class StreamingAtem extends AtemLink {
    constructor(options = {}) {
        super(options);
        this.name = "Main ATEM";
        this.host = DEFAULTS.streamAtemHost;
        this.onStreaming = options.onStreaming || (() => {});
        this.streaming = null; // null until the ATEM has told us
    }

    configure(cfg = {}) {
        if (cfg.streamAtemHost !== undefined) this.host = String(cfg.streamAtemHost).trim();
    }

    toConfig() {
        return { streamAtemHost: this.host };
    }

    status() {
        return {
            ...this.toConfig(),
            streamAtemConnected: this.connected,
            streamAtemStreaming: this.streaming,
            streamAtemError: this.lastError,
        };
    }

    _onConnected() {
        this._onState();
    }

    _onState() {
        if (!this.connected) return;
        const state = this.atem?.state?.streaming?.status?.state;
        const streaming = state === STREAM_ON_AIR ? true : state === STREAM_IDLE ? false : this.streaming;
        if (streaming === this.streaming) return;
        this.streaming = streaming;
        this.log.log(`${this.name}: ${streaming ? "streaming" : "not streaming"}.`);
        this.onStreaming(streaming);
        this.onChange();
    }
}

module.exports = { AtemMonitor, StreamingAtem, DEFAULTS };

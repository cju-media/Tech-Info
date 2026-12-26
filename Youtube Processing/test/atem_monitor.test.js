const test = require("node:test");
const assert = require("node:assert");
const { EventEmitter } = require("events");
const { AtemMonitor, StreamingAtem } = require("../atem_monitor");

function makeFake() {
    const sent = [];
    const instances = [];
    class FakeAtem extends EventEmitter {
        constructor() { super(); this.state = { video: { mixEffects: [{ programInput: 2 }] } }; instances.push(this); }
        async connect(addr) { this.addr = addr; }
        async disconnect() {}
        async destroy() {}
        async changeProgramInput(i) { sent.push(i); this.state.video.mixEffects[0].programInput = i; }
    }
    return { FakeAtem, sent, instances };
}

const quiet = { log() {}, error() {} };

function monitor(fake, lookup = async () => "192.168.112.31") {
    return new AtemMonitor({ AtemClass: fake.FakeAtem, lookup, log: quiet });
}

test("switches to live input then idle input once connected", async () => {
    const fake = makeFake();
    const m = monitor(fake);
    await m.connect();
    fake.instances[0].emit("connected");
    assert.strictEqual(await m.streamWentLive(), true);
    assert.strictEqual(await m.streamEnded(), true);
    assert.deepStrictEqual(fake.sent, [2, 1]);
    assert.strictEqual(m.status().atemProgramInput, 1);
    await m.stop();
});

test("a switch asked for while disconnected is sent on connect", async () => {
    const fake = makeFake();
    const m = monitor(fake);
    await m.connect();
    await m.streamWentLive();
    assert.deepStrictEqual(fake.sent, []);
    assert.strictEqual(m.status().atemPendingInput, 2);
    fake.instances[0].emit("connected");
    await new Promise(r => setImmediate(r));
    assert.deepStrictEqual(fake.sent, [2]);
    assert.strictEqual(m.status().atemPendingInput, null);
    await m.stop();
});

test("auto-switch off skips stream events but manual test still works", async () => {
    const fake = makeFake();
    const m = monitor(fake);
    m.configure({ atemAutoSwitch: false });
    await m.connect();
    fake.instances[0].emit("connected");
    assert.strictEqual(await m.streamWentLive(), false);
    assert.strictEqual(await m.switchTo(1, "test", { force: true }), true);
    assert.deepStrictEqual(fake.sent, [1]);
    await m.stop();
});

test("falls back to the configured IP when the name won't resolve", async () => {
    const fake = makeFake();
    const m = monitor(fake, async () => { throw new Error("ENOTFOUND"); });
    await m.connect();
    assert.strictEqual(fake.instances[0].addr, "192.168.112.31");
    await m.stop();
});

test("configure accepts custom inputs and round-trips to config", () => {
    const m = monitor(makeFake());
    m.configure({ atemLiveInput: "3", atemIdleInput: "4", atemHost: " 10.0.0.5 " });
    assert.deepStrictEqual(m.toConfig(), {
        atemHost: "10.0.0.5", atemFallbackIp: "192.168.112.31",
        atemLiveInput: 3, atemIdleInput: 4, atemAutoSwitch: true,
    });
});

test("the main ATEM reports only real starts and stops, and is never written to", async () => {
    const fake = makeFake();
    const seen = [];
    const s = new StreamingAtem({ AtemClass: fake.FakeAtem, lookup: async (h) => h, log: quiet, onStreaming: (v) => seen.push(v) });
    await s.connect();
    const atem = fake.instances[0];
    const to = (state) => { atem.state.streaming = { status: { state } }; atem.emit("stateChanged"); };
    atem.state.streaming = { status: { state: 1 } };
    atem.emit("connected");
    to(2); to(4);        // connecting, on air
    to(2); to(4);        // network drop and recovery
    atem.emit("disconnected");
    atem.emit("connected");
    to(32); to(1);       // stopping, idle
    assert.deepStrictEqual(seen, [false, true, false]);
    assert.deepStrictEqual(fake.sent, []);
    await s.stop();
});

const test = require("node:test");
const assert = require("node:assert");
const { MonitorRule, followsYoutube } = require("../monitor_rule");

// 2026-12-27 is a Sunday; Pacific is UTC-8.
const pacific = (day, time) => new Date(`2026-12-${day}T${time}-08:00`);

function setup(day, time) {
    const calls = [];
    const r = new MonitorRule({
        onLive: () => calls.push("live"), onEnded: () => calls.push("ended"), now: () => r.time,
    });
    r.time = pacific(day, time);
    r.at = (t) => { r.time = pacific(day, t); r.check(); };
    return { r, calls };
}

test("the YouTube window is Sunday 8:00 AM up to 1:00 PM Pacific", () => {
    assert.strictEqual(followsYoutube(pacific(27, "07:59:59")), false);
    assert.strictEqual(followsYoutube(pacific(27, "08:00:00")), true);
    assert.strictEqual(followsYoutube(pacific(27, "12:59:59")), true);
    assert.strictEqual(followsYoutube(pacific(27, "13:00:00")), false);
    assert.strictEqual(followsYoutube(pacific(26, "10:30:00")), false);
    assert.strictEqual(followsYoutube(pacific(28, "10:30:00")), false);
    // Daylight time (UTC-7), a Sunday.
    assert.strictEqual(followsYoutube(new Date("2026-07-05T08:00:00-07:00")), true);
    assert.strictEqual(followsYoutube(new Date("2026-07-05T13:00:00-07:00")), false);
});

test("Sunday service: waits for YouTube, ignores the ATEM", () => {
    const { r, calls } = setup(27, "10:00:00");
    r.setYoutubeLive(false);
    r.setAtemLive(false);
    r.setAtemLive(true);
    assert.deepStrictEqual(calls, []);
    r.setYoutubeLive(true);
    r.setYoutubeLive(true);
    assert.deepStrictEqual(calls, ["live"]);
    r.setAtemLive(false); // the ATEM stops; YouTube still says live for a while
    assert.deepStrictEqual(calls, ["live", "ended"]);
    r.check();
    r.setYoutubeLive(false);
    assert.deepStrictEqual(calls, ["live", "ended"]);
});

test("Sunday service: YouTube ending first does not end it, the ATEM stopping does", () => {
    const { r, calls } = setup(27, "10:25:00");
    r.setAtemLive(true);
    r.setYoutubeLive(true);
    r.setYoutubeLive(false);
    r.at("13:00:00");
    assert.deepStrictEqual(calls, ["live"]);
    r.setAtemLive(false);
    assert.deepStrictEqual(calls, ["live", "ended"]);
    r.setAtemLive(true); // the next event
    assert.deepStrictEqual(calls, ["live", "ended", "live"]);
});

test("Sunday service with the main ATEM never reached: goes by YouTube alone", () => {
    const { r, calls } = setup(27, "10:25:00");
    r.setYoutubeLive(true);
    r.setYoutubeLive(false);
    assert.deepStrictEqual(calls, ["live", "ended"]);
});

test("other times: follows the ATEM, ignores YouTube", () => {
    const { r, calls } = setup(26, "19:00:00");
    r.setYoutubeLive(false);
    r.setAtemLive(false);
    r.setYoutubeLive(true);
    r.setYoutubeLive(false);
    assert.deepStrictEqual(calls, []);
    r.setAtemLive(true);
    assert.deepStrictEqual(calls, ["live"]);
    r.setYoutubeLive(true);
    r.setYoutubeLive(false);
    assert.deepStrictEqual(calls, ["live"]);
    r.setAtemLive(false);
    assert.deepStrictEqual(calls, ["live", "ended"]);
});

test("8 AM: an ATEM already streaming goes off until YouTube is live", () => {
    const { r, calls } = setup(27, "07:50:00");
    r.setYoutubeLive(false);
    r.setAtemLive(true);
    r.at("08:00:00");
    assert.deepStrictEqual(calls, ["live", "ended"]);
    r.setYoutubeLive(true);
    assert.deepStrictEqual(calls, ["live", "ended", "live"]);
});

test("8 AM: a stream already on YouTube stays up", () => {
    const { r, calls } = setup(27, "07:50:00");
    r.setAtemLive(true);
    r.setYoutubeLive(true);
    r.at("08:00:00");
    assert.deepStrictEqual(calls, ["live"]);
});

test("1 PM: a service that runs over stays up until the ATEM stops", () => {
    const { r, calls } = setup(27, "10:25:00");
    r.setAtemLive(true);
    r.setYoutubeLive(true);
    r.at("13:00:00");
    r.setYoutubeLive(false);
    assert.deepStrictEqual(calls, ["live"]);
    r.setAtemLive(false);
    assert.deepStrictEqual(calls, ["live", "ended"]);
});

test("1 PM: an event that started streaming at 12:45, not on YouTube, is shown", () => {
    const { r, calls } = setup(27, "12:45:00");
    r.setYoutubeLive(false);
    r.setAtemLive(true);
    assert.deepStrictEqual(calls, []);
    r.at("13:00:00");
    assert.deepStrictEqual(calls, ["live"]);
});

test("starting up with nothing known or nothing live sends no switch", () => {
    const { r, calls } = setup(26, "19:00:00");
    r.check();
    r.setYoutubeLive(false);
    r.setAtemLive(false);
    assert.deepStrictEqual(calls, []);
});

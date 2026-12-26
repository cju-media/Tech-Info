// Decides when the Sanctuary Monitor shows the stream feed.
//
//   Sundays 8 AM to 1 PM Pacific: while the YouTube stream is live.
//   Any other time:               while the main ATEM itself is streaming,
//                                 wherever it streams to.
//
// It calls onLive() / onEnded() only when the answer changes, so a manual change
// on the monitor is left alone until the next start or end. This file only
// decides; atem_monitor.js talks to the ATEMs.

const TIME_ZONE = "America/Los_Angeles";
const YOUTUBE_DAY = "Sun";
const YOUTUBE_FROM_HOUR = 8;   // 8:00 AM, included
const YOUTUBE_UNTIL_HOUR = 13; // 1:00 PM, not included

const clock = new Intl.DateTimeFormat("en-US", {
    timeZone: TIME_ZONE, weekday: "short", hour: "numeric", hourCycle: "h23",
});

function followsYoutube(date) {
    const parts = Object.fromEntries(clock.formatToParts(date).map(p => [p.type, p.value]));
    const hour = parseInt(parts.hour);
    return parts.weekday === YOUTUBE_DAY && hour >= YOUTUBE_FROM_HOUR && hour < YOUTUBE_UNTIL_HOUR;
}

class MonitorRule {
    constructor({ onLive, onEnded, now = () => new Date() }) {
        this.onLive = onLive;
        this.onEnded = onEnded;
        this.now = now;
        // null = not known yet. Losing contact keeps the last known value, so an
        // outage never looks like a stream ending.
        this.youtubeLive = null;
        this.atemLive = null;
        this.showing = false;
        // True once YouTube has been live during the ATEM's current stream.
        this.atemStreamWasOnYoutube = false;
    }

    source() {
        return followsYoutube(this.now()) ? "youtube" : "atem";
    }

    setYoutubeLive(live) {
        this.youtubeLive = live;
        this.check();
    }

    setAtemLive(live) {
        if (live !== this.atemLive) this.atemStreamWasOnYoutube = false;
        this.atemLive = live;
        this.check();
    }

    // Also run on a timer, so that 8 AM and 1 PM take effect by themselves.
    check() {
        if (this.atemLive && this.youtubeLive) this.atemStreamWasOnYoutube = true;

        const source = this.source();
        const live = source === "youtube" ? this.youtubeLive : this.atemLive;
        if (live === null || live === this.showing) return;

        // The service is over on YouTube but the ATEM was left streaming: don't
        // bring the feed back when 1 PM comes.
        if (live && source === "atem" && this.atemStreamWasOnYoutube && !this.youtubeLive) return;

        this.showing = live;
        const name = source === "youtube" ? "YouTube stream" : "main ATEM stream";
        if (live) this.onLive(`${name} is live`);
        else this.onEnded(`${name} is not live`);
    }
}

module.exports = { MonitorRule, followsYoutube };

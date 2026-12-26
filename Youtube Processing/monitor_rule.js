// Decides when the Sanctuary Monitor shows the stream feed.
//
//   Starts, Sundays 8 AM to 1 PM Pacific: when the YouTube stream goes live.
//   Starts, any other time:               when the main ATEM itself goes live,
//                                         wherever it streams to.
//   Ends, always:                         when the main ATEM stops streaming.
//                                         YouTube runs behind the room, so it
//                                         would hold the feed up too long.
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

        const onYoutubeTime = this.source() === "youtube";
        if (this.showing) {
            const reason = this.endReason(onYoutubeTime);
            if (!reason) return;
            this.showing = false;
            this.onEnded(reason);
        } else if (onYoutubeTime ? this.youtubeLive && this.atemLive !== false : this.atemLive) {
            // (YouTube can say "live" for a while after the ATEM has stopped.)
            this.showing = true;
            this.onLive(onYoutubeTime ? "YouTube is live" : "main ATEM is streaming");
        }
    }

    endReason(onYoutubeTime) {
        if (this.atemLive === false) return "main ATEM stopped streaming";
        if (this.youtubeLive !== false) return null;
        // Never heard from the main ATEM: YouTube is all there is to go by.
        if (this.atemLive === null) return "YouTube stream ended";
        // 8 AM came with the ATEM already streaming but not on YouTube yet.
        if (onYoutubeTime && !this.atemStreamWasOnYoutube) return "waiting for YouTube to go live";
        return null;
    }
}

module.exports = { MonitorRule, followsYoutube };

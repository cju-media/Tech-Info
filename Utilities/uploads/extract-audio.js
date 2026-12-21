// Copies the audio track out of an MP4/MOV into its own .m4a, in the browser.
//
// A full service downloaded from YouTube Studio can be over a gigabyte, but the
// sermon video only needs its sound. Nothing is re-encoded: the audio samples
// are referenced as slices of the original file, so the video is never read
// into memory, and the track's own timing table is kept, so times in the .m4a
// match times in the video.
(function (root) {
    const CONTAINERS = new Set(['mdia', 'minf', 'stbl']);

    function boxType(view, at) {
        return String.fromCharCode(view.getUint8(at), view.getUint8(at + 1), view.getUint8(at + 2), view.getUint8(at + 3));
    }

    // Size and type of the box at `at`; `available` is what's left to the end of its parent.
    function readHeader(view, at, available) {
        let size = view.getUint32(at);
        let header = 8;
        if (size === 1) {
            size = Number(view.getBigUint64(at + 8));
            header = 16;
        } else if (size === 0) {
            size = available;
        }
        if (size < header || size > available) throw new Error('The video file looks incomplete. Download it again.');
        return { type: boxType(view, at + 4), size, header };
    }

    function children(bytes) {
        const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
        const list = [];
        for (let at = 0; at + 8 <= bytes.byteLength;) {
            const { type, size, header } = readHeader(view, at, bytes.byteLength - at);
            list.push({ type, body: bytes.subarray(at + header, at + size) });
            at += size;
        }
        return list;
    }

    function find(bytes, ...path) {
        let body = bytes;
        for (const type of path) {
            const box = children(body).find(b => b.type === type);
            if (!box) return null;
            body = box.body;
        }
        return body;
    }

    function box(type, ...parts) {
        const size = 8 + parts.reduce((sum, p) => sum + p.byteLength, 0);
        const out = new Uint8Array(size);
        new DataView(out.buffer).setUint32(0, size);
        for (let i = 0; i < 4; i++) out[4 + i] = type.charCodeAt(i);
        let at = 8;
        for (const p of parts) { out.set(p, at); at += p.byteLength; }
        return out;
    }

    const viewOf = (bytes) => new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);

    // [{offset, size}] in the original file, one per chunk of audio samples.
    function readChunks(stbl) {
        const stsc = find(stbl, 'stsc');
        const stsz = find(stbl, 'stsz');
        const stco = find(stbl, 'stco');
        const co64 = find(stbl, 'co64');
        if (!stsc || !stsz || !(stco || co64)) throw new Error("Couldn't read the video's audio track.");

        const offsets = [];
        const ov = viewOf(stco || co64);
        for (let i = 0, n = ov.getUint32(4); i < n; i++) {
            offsets.push(stco ? ov.getUint32(8 + i * 4) : Number(ov.getBigUint64(8 + i * 8)));
        }

        const sv = viewOf(stsz);
        const fixedSize = sv.getUint32(4);
        const sampleCount = sv.getUint32(8);
        const cv = viewOf(stsc);
        const runs = cv.getUint32(4);

        const chunks = [];
        let run = 0;
        let sample = 0;
        for (let c = 0; c < offsets.length; c++) {
            while (run + 1 < runs && cv.getUint32(8 + (run + 1) * 12) <= c + 1) run++;
            const inChunk = Math.min(cv.getUint32(8 + run * 12 + 4), sampleCount - sample);
            let size = fixedSize * inChunk;
            if (!fixedSize) for (let i = 0; i < inChunk; i++) size += sv.getUint32(12 + (sample + i) * 4);
            sample += inChunk;
            chunks.push({ offset: offsets[c], size });
        }
        if (!sample || sample !== sampleCount) throw new Error("Couldn't read the video's audio track.");
        return chunks;
    }

    // The track again, with its chunk offsets replaced (and references to dropped tracks removed).
    function rebuildTrack(body, chunkOffsets) {
        return children(body).filter(b => b.type !== 'tref').map(b => {
            if (b.type === 'stco' || b.type === 'co64') return box('stco', chunkOffsets);
            return CONTAINERS.has(b.type) ? box(b.type, ...rebuildTrack(b.body, chunkOffsets)) : box(b.type, b.body);
        });
    }

    // The .m4a of the first audio track in `file` (a File or Blob).
    async function extractAudio(file) {
        let moov = null;
        for (let at = 0; at + 8 <= file.size && !moov;) {
            const head = await file.slice(at, at + 16).arrayBuffer();
            const padded = new Uint8Array(16);
            padded.set(new Uint8Array(head));
            const { type, size, header } = readHeader(viewOf(padded), 0, file.size - at);
            if (type === 'moov') moov = new Uint8Array(await file.slice(at + header, at + size).arrayBuffer());
            at += size;
        }
        if (!moov) throw new Error("This doesn't look like an MP4 video.");

        const track = children(moov).filter(b => b.type === 'trak').map(b => b.body).find(body => {
            const hdlr = find(body, 'mdia', 'hdlr');
            return hdlr && boxType(viewOf(hdlr), 8) === 'soun';
        });
        if (!track) throw new Error('This video has no audio track.');

        const chunks = readChunks(find(track, 'mdia', 'minf', 'stbl'));
        for (const c of chunks) {
            if (c.offset + c.size > file.size) throw new Error('The video file looks incomplete. Download it again.');
        }

        const table = new Uint8Array(8 + chunks.length * 4);
        const tv = viewOf(table);
        tv.setUint32(4, chunks.length);
        const mvhd = box('mvhd', find(moov, 'mvhd'));
        const buildMoov = () => box('moov', mvhd, box('trak', ...rebuildTrack(track, table)));

        const ftyp = box('ftyp', new TextEncoder().encode('M4A \0\0\0\0M4A mp42isom'));
        // The offset table's size is fixed, so the header's length is known before its contents.
        let at = ftyp.byteLength + buildMoov().byteLength + 8;
        const audioBytes = chunks.reduce((sum, c) => sum + c.size, 0);
        chunks.forEach((c, i) => { tv.setUint32(8 + i * 4, at); at += c.size; });

        const mdat = new Uint8Array(8);
        viewOf(mdat).setUint32(0, 8 + audioBytes);
        mdat.set(new TextEncoder().encode('mdat'), 4);
        return new Blob([ftyp, buildMoov(), mdat, ...chunks.map(c => file.slice(c.offset, c.offset + c.size))],
                        { type: 'audio/mp4' });
    }

    root.extractAudio = extractAudio;
    if (typeof module !== 'undefined') module.exports = { extractAudio };
})(typeof window !== 'undefined' ? window : globalThis);

import {centerAutoCaptions, isGeneratedCaption, versionedMediaUrl} from './VideoPlayer';

// Build a fake TextTrack whose cues mimic what the browser parses from a .vtt file.
const makeTrack = (cues) => ({cues});

describe('centerAutoCaptions', () => {
    test('re-centers YouTube auto-caption cues (align:start position:0%)', () => {
        const track = makeTrack([
            {align: 'start', position: 0, line: 'auto', size: 100, text: 'hello'},
            {align: 'start', position: 0, line: 'auto', size: 100, text: 'world'},
        ]);

        const changed = centerAutoCaptions(track);

        expect(changed).toBe(2);
        for (const cue of track.cues) {
            expect(cue.align).toBe('center');
            expect(cue.position).toBe('auto');
            expect(cue.line).toBe('auto');
        }
    });

    test('leaves deliberately-positioned cues untouched', () => {
        const track = makeTrack([
            // Already centered (no cue settings in the .vtt file).
            {align: 'center', position: 'auto', line: 'auto'},
            // Deliberately placed at the top, right-aligned.
            {align: 'end', position: 90, line: 0},
        ]);

        const changed = centerAutoCaptions(track);

        expect(changed).toBe(0);
        expect(track.cues[0].align).toBe('center');
        expect(track.cues[1].align).toBe('end');
        expect(track.cues[1].position).toBe(90);
        expect(track.cues[1].line).toBe(0);
    });

    test('does not touch a left/bottom cue that was deliberately given a line', () => {
        // align:start + position:0 but an explicit line -> intentional placement, not the auto-caption
        // signature (YouTube never sets line).  Must be left alone.
        const track = makeTrack([
            {align: 'start', position: 0, line: 0},
        ]);

        const changed = centerAutoCaptions(track);

        expect(changed).toBe(0);
        expect(track.cues[0]).toEqual({align: 'start', position: 0, line: 0});
    });

    test('handles a track with no cues yet (mode disabled)', () => {
        expect(centerAutoCaptions({cues: null})).toBe(0);
        expect(centerAutoCaptions(null)).toBe(0);
        expect(centerAutoCaptions(undefined)).toBe(0);
    });

    test('only normalizes the auto-caption cues in a mixed track', () => {
        const track = makeTrack([
            {align: 'start', position: 0, line: 'auto'},
            {align: 'end', position: 90, line: 0},
        ]);

        const changed = centerAutoCaptions(track);

        expect(changed).toBe(1);
        expect(track.cues[0].align).toBe('center');
        expect(track.cues[1].align).toBe('end');
    });
});

describe('versionedMediaUrl', () => {
    test('a file replaced in place gets a new URL', () => {
        const before = versionedMediaUrl('videos/a b/x.mp4', '2026-12-19T20:56:00+00:00');
        const after = versionedMediaUrl('videos/a b/x.mp4', '2026-12-19T20:58:45+00:00');
        expect(before).toBe('/media/videos/a%20b/x.mp4?v=2026-12-19T20%3A56%3A00%2B00%3A00');
        expect(after).not.toBe(before);
    });

    test('without a modification time it is the plain URL', () => {
        expect(versionedMediaUrl('videos/x.mp4', null)).toBe('/media/videos/x.mp4');
    });
});

describe('isGeneratedCaption', () => {
    const generated = {language: 'en', model: 'large-v3-turbo'};

    test('the caption file in the generated language is the generated one', () => {
        expect(isGeneratedCaption('videos/A Video.en.vtt', generated)).toBe(true);
    });

    test('captions in another language or format were downloaded', () => {
        expect(isGeneratedCaption('videos/A Video.es.vtt', generated)).toBe(false);
        expect(isGeneratedCaption('videos/A Video.en.srt', generated)).toBe(false);
    });

    test('nothing is generated for a Video whose captions were all downloaded', () => {
        expect(isGeneratedCaption('videos/A Video.en.vtt', null)).toBe(false);
        expect(isGeneratedCaption('videos/A Video.en.vtt', undefined)).toBe(false);
        expect(isGeneratedCaption('videos/A Video.en.vtt', {})).toBe(false);
    });
});

import {handleEvents} from './Events';
import {toast} from './components/ui';

jest.mock('./components/ui', () => ({toast: jest.fn()}));

const notify = (url) => ({event: 'user_notify_message', message: 'Transcoding video.mp4', dt: '2026-10-12', url});

afterEach(() => {
    toast.mockClear();
});

describe('user_notify_message', () => {
    it('a notification without a URL is plain text, not a link', () => {
        handleEvents([notify(null)]);

        expect(toast).toHaveBeenCalledTimes(1);
        const options = toast.mock.calls[0][0];
        expect(options.title).toBe('Transcoding video.mp4');
        expect(options.description).toBeFalsy();
        expect(options.onClick).toBeFalsy();
    });

    it('a shared page opens its URL when clicked', () => {
        const open = jest.spyOn(window, 'open').mockImplementation(() => null);
        handleEvents([notify('/archive/1')]);

        const options = toast.mock.calls[0][0];
        expect(options.description).toBe('Click here to view the shared page');
        options.onClick();
        expect(open).toHaveBeenCalledWith('/archive/1', '_self');
        open.mockRestore();
    });
});

describe('torrent_refused', () => {
    it('says which torrent was refused, and why', () => {
        handleEvents([{event: 'torrent_refused', subject: 'torrents', dt: '2026-11-29',
            message: 'planet was removed: Torrents cannot be saved in the media directory itself'}]);

        expect(toast).toHaveBeenCalledTimes(1);
        const options = toast.mock.calls[0][0];
        expect(options.title).toBe('Torrent Refused');
        expect(options.description).toContain('planet was removed');
    });
});

describe('torrent_not_loaded', () => {
    it('says which torrent qBittorrent could not load', () => {
        handleEvents([{event: 'torrent_not_loaded', subject: 'torrents', dt: '2026-12-13',
            message: 'planet could not be loaded by qBittorrent'}]);

        expect(toast).toHaveBeenCalledTimes(1);
        const options = toast.mock.calls[0][0];
        expect(options.title).toBe('Torrent Not Loaded');
        expect(options.description).toContain('planet could not be loaded');
    });
});

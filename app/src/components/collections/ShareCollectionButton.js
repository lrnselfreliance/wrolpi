import React from 'react';
import {Button} from '../ui';
import {ShareTorrentModal} from '../ShareTorrentModal';
import {useWROLMode} from '../../hooks/customHooks';

/**
 * Share a Collection's directory (relative to the media directory) as a torrent.  A Collection without a directory
 * (e.g. some Domains) has nothing to share.  A Playlist's directory is its hard-linked copy of its items, in order,
 * so it can be shared whatever the receiver's library looks like.
 */
export function ShareCollectionButton({directory, size = 'small'}) {
    const [open, setOpen] = React.useState(false);
    const wrolModeEnabled = useWROLMode();

    return <>
        <Button type='button'
                size={size}
                icon='share'
                color='violet'
                disabled={wrolModeEnabled || !directory}
                title={directory ? 'Share this directory as a torrent' : 'Set a directory to share it'}
                onClick={() => setOpen(true)}
        >Share</Button>
        {directory && <ShareTorrentModal open={open} onClose={() => setOpen(false)} path={directory}/>}
    </>;
}

export default ShareCollectionButton;

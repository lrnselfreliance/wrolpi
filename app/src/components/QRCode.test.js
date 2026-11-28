import React from 'react';
import {fireEvent, screen, waitFor, within} from '@testing-library/react';
import {renderWithProviders} from '../test-utils';
import {QRCodeButton, QRCodeImage} from './QRCode';

describe('QRCode', () => {
    it('draws the code on a white field which night mode filters as a unit', () => {
        renderWithProviders(<QRCodeImage value='https://example.com/a' size={128}/>);
        // react-qr-code titles its svg with the value.
        const svg = screen.getByTitle('https://example.com/a').closest('svg');
        expect(svg).toHaveAttribute('height', '128');
        const field = svg.parentElement;
        expect(field).toHaveClass('media');
        expect(field).toHaveStyle({backgroundColor: '#ffffff'});
    });

    it('opens a modal of the code from its button, then closes it', async () => {
        renderWithProviders(<QRCodeButton value='WIFI:S:x;;' label='Show the code' header='Scan this'>
            <p>Beneath the code</p>
        </QRCodeButton>);
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', {name: 'Show the code'}));
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByText('Scan this')).toBeInTheDocument();
        expect(within(dialog).getByTitle('WIFI:S:x;;')).toBeInTheDocument();
        expect(within(dialog).getByText('Beneath the code')).toBeInTheDocument();

        fireEvent.keyDown(dialog, {key: 'Escape'});
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    });

    it('titles the modal with the button label when no header is given', async () => {
        renderWithProviders(<QRCodeButton value='x' label='Join the hotspot'/>);
        fireEvent.click(screen.getByRole('button', {name: 'Join the hotspot'}));
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByText('Join the hotspot')).toBeInTheDocument();
    });
});

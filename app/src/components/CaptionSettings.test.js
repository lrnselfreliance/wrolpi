import React from 'react';
import {screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {CaptionSettingsForm} from './Download';
import {createTestForm, renderUI} from '../test-utils';

const getToggles = () => screen.getAllByTestId('toggle').map(i => i.querySelector('input') || i);

describe('CaptionSettingsForm', () => {
    it('shows the download settings of the form', () => {
        const form = createTestForm({settings: {generate_captions: true, require_captions: false}});

        renderUI(<CaptionSettingsForm form={form}/>);

        expect(screen.getByText('Generate missing captions')).toBeInTheDocument();
        expect(screen.getByText('Fail download if captions do not exist')).toBeInTheDocument();
        const [generateToggle, requireToggle] = getToggles();
        expect(generateToggle).toBeChecked();
        expect(requireToggle).not.toBeChecked();
    });

    it('each toggle changes only its own setting', async () => {
        const form = createTestForm({settings: {generate_captions: false, require_captions: false}});

        renderUI(<CaptionSettingsForm form={form}/>);
        const [generateToggle, requireToggle] = getToggles();

        await userEvent.click(requireToggle);
        expect(form.formData.settings.require_captions).toBe(true);
        expect(form.formData.settings.generate_captions).toBe(false);

        await userEvent.click(generateToggle);
        expect(form.formData.settings.generate_captions).toBe(true);
    });

    it('edits the global config when it has no path prefix', async () => {
        const form = createTestForm({generate_captions: false, require_captions: false});

        renderUI(<CaptionSettingsForm form={form} captionsPathPrefix=''/>);
        const [generateToggle] = getToggles();

        await userEvent.click(generateToggle);
        expect(form.formData.generate_captions).toBe(true);
    });
});

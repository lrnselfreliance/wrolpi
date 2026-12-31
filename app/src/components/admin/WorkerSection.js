import React from 'react';
import {Button, Group, Header, Message, Panel, Stack, Status, Text, TextInput, toast} from '../ui';
import {SettingsContext} from '../../contexts/contexts';
import {downloadWorkerModel, getWorkerStatus, saveSettings as saveSettingsApi} from '../../api';
import {useWROLMode} from '../../hooks/customHooks';

const POLL_MS = 5000;

/** How the Worker transcribes, in words: its GPU and memory, or the CPU. */
export function describeEngine(engine) {
    if (!engine) return null;
    if (engine.device === 'cuda' && engine.gpu) {
        const gigabytes = Math.round(engine.gpu.memory_mib / 1024);
        return `${engine.gpu.name} (${gigabytes} GB)`;
    }
    return 'CPU (slow)';
}

/** The Worker's jobs, in words. */
export function describeQueue(status) {
    const running = status?.running ? 1 : 0;
    const queued = status?.queued || 0;
    if (!running && !queued) return 'Idle';
    return `${running} running, ${queued} waiting`;
}

/**
 * Settings for the Worker: a WROLPi in Docker, usually on a faster computer, which does heavy jobs (Whisper
 * captions) for this WROLPi.  Shows the saved Worker's status and models while the page is open.
 */
export function WorkerSection() {
    const {settings, fetchSettings} = React.useContext(SettingsContext);
    const wrolModeEnabled = useWROLMode();
    const savedUrl = settings?.worker_url || '';
    const [url, setUrl] = React.useState(savedUrl);
    const [saving, setSaving] = React.useState(false);
    // {url, status, error} from the API; null until the first answer.
    const [worker, setWorker] = React.useState(null);
    // The models whose download is being asked for.  After that the Worker's status says how each download goes.
    const [downloading, setDownloading] = React.useState([]);

    // The saved URL arrives after the first render, and changes when it is saved.
    React.useEffect(() => {
        setUrl(savedUrl);
    }, [savedUrl]);

    React.useEffect(() => {
        setWorker(null);
        if (!savedUrl) {
            return;
        }
        let stopped = false;
        let timer = null;
        const poll = async () => {
            try {
                const result = await getWorkerStatus();
                if (!stopped) setWorker(result);
            } catch (e) {
                if (!stopped) setWorker({url: savedUrl, status: null, error: e.message});
            }
            if (!stopped) timer = window.setTimeout(poll, POLL_MS);
        };
        poll();
        return () => {
            stopped = true;
            window.clearTimeout(timer);
        };
    }, [savedUrl]);

    const handleSave = async () => {
        setSaving(true);
        try {
            const response = await saveSettingsApi({worker_url: url.trim()});
            if (response.ok) {
                await fetchSettings();
            }
        } finally {
            setSaving(false);
        }
    };

    const handleDownload = async (model) => {
        setDownloading(i => [...i, model]);
        try {
            await downloadWorkerModel(model);
            toast({
                type: 'info', title: 'Downloading', time: 5000,
                description: `The Worker is downloading the ${model} model.  This can take several minutes.`,
            });
            // The status now has this download: it is what keeps the button busy, and reports a failure.
            setWorker(await getWorkerStatus());
        } catch (e) {
            // `downloadWorkerModel` told the user why.
            console.error(e);
        } finally {
            setDownloading(i => i.filter(j => j !== model));
        }
    };

    const status = worker?.status;
    const engine = status?.engine;
    const models = status?.models || {};
    // Downloads the Worker has not finished, or that failed: {model: {status, error}}.
    const downloads = status?.downloads || {};
    const isDownloading = (model) => downloading.includes(model)
        || ['queued', 'running'].includes(downloads[model]?.status);
    const downloadError = (model) => ['failed', 'cancelled'].includes(downloads[model]?.status)
        ? (downloads[model].error || 'The download was stopped.') : null;
    const recommended = status?.recommended_model;

    let state = null;
    if (savedUrl && !worker) {
        state = <Status kind='active'>Checking</Status>;
    } else if (worker?.error) {
        state = <Status kind='failed'>Unreachable</Status>;
    } else if (status && !status.ready) {
        state = <Status kind='active'>Starting</Status>;
    } else if (status) {
        state = <Status kind='complete'>Ready</Status>;
    }

    return <Panel>
        <Header as='h3' icon='microchip'>Worker</Header>
        <p>
            A Worker does heavy jobs for this WROLPi, such as generating a video's captions with Whisper.
            It runs on a WROLPi in Docker, usually a faster computer: start <b>worker</b> in the Services list of
            that WROLPi's Controller page, then enter its address here.
        </p>
        <Group align='flex-end' wrap='wrap'>
            <TextInput
                label='Worker URL'
                placeholder='http://192.0.2.5:8090'
                value={url}
                disabled={saving || !!wrolModeEnabled}
                onChange={e => setUrl(e.target.value)}
                style={{flex: 1, minWidth: '16em'}}
            />
            <Button
                role='save'
                loading={saving}
                disabled={saving || !!wrolModeEnabled || url.trim() === savedUrl}
                onClick={handleSave}
            >
                Save
            </Button>
        </Group>

        {savedUrl && <Stack gap='sm' mt='md'>
            <Group wrap='wrap'>
                {state}
                {status?.ready && <Text size='sm'>Transcribes with: {describeEngine(engine)}</Text>}
                {status?.ready && <Text size='sm' c='var(--muted)'>{describeQueue(status)}</Text>}
            </Group>
            {worker?.error && <Message kind='error' title='The Worker cannot be used'>{worker.error}</Message>}
            {status && !status.ready && <Message kind='info'>The Worker is starting: it is testing its GPU.</Message>}
            {engine?.reason && <Message kind='warning' title='The Worker is not using a GPU'>
                {engine.reason}
            </Message>}
            {status?.ready && recommended && !models[recommended] && <Message kind='warning'>
                The Worker has not downloaded its recommended model ({recommended}).  Captions cannot be generated
                until it has.
            </Message>}
            {status?.ready && <Stack gap='xs'>
                <Text fw={600} size='sm'>Whisper models</Text>
                {Object.keys(models).map(model => <Group key={model} justify='space-between' wrap='nowrap'
                                                        data-testid={`worker-model-${model}`}>
                    <div>
                        <Text size='sm'>{model}{model === recommended ? ' (recommended)' : ''}</Text>
                        {!models[model] && !isDownloading(model) && downloadError(model) &&
                            <Text size='sm' c='var(--danger)'>Download failed: {downloadError(model)}</Text>}
                    </div>
                    {models[model]
                        ? <Status kind='complete'>Downloaded</Status>
                        : <Button
                            size='small'
                            icon='download'
                            loading={isDownloading(model)}
                            disabled={isDownloading(model) || !!wrolModeEnabled}
                            onClick={() => handleDownload(model)}
                        >
                            Download
                        </Button>}
                </Group>)}
            </Stack>}
        </Stack>}
    </Panel>;
}

import React from "react";
import {useDropzone} from "react-dropzone";
import {humanFileSize} from "../Common";
import {
    Button,
    Checkbox,
    Group,
    Header,
    IconButton,
    Message,
    Panel,
    Progress,
    Stack,
    Table,
    Text,
    TextInput,
    toast,
} from "../ui";
import {
    ALGORITHMS,
    algorithmForChecksum,
    DEFAULT_ALGORITHMS,
    hashFile,
    HashCancelled,
    normalizeChecksum,
} from "./hashing";

let nextFileId = 1;

const DIGEST_STYLE = {fontFamily: 'monospace', wordBreak: 'break-all', userSelect: 'all'};

const copyDigest = async (digest) => {
    try {
        await navigator.clipboard.writeText(digest);
        toast({type: 'success', title: 'Copied', time: 2000});
    } catch (e) {
        // The clipboard API is unavailable outside a secure context; the digest is still selectable.
        toast({type: 'error', title: 'Could not copy', description: 'Select the hash and copy it by hand.'});
    }
}

function FileResult({entry, checksum, onRemove}) {
    const {file, status, bytes, digests, error, startedAt, finishedAt} = entry;

    let progress = null;
    if (status === 'queued') {
        progress = <Text size='sm' c='dimmed'>Waiting...</Text>;
    } else if (status === 'hashing') {
        const elapsed = (Date.now() - startedAt) / 1000;
        const speed = elapsed > 0 ? ` · ${humanFileSize(bytes / elapsed)}/s` : '';
        const percent = file.size > 0 ? (bytes / file.size) * 100 : 0;
        progress = <Progress percent={percent}
                             label={`${humanFileSize(bytes)} / ${humanFileSize(file.size)}${speed}`}/>;
    }

    const checksumAlgorithm = checksum ? algorithmForChecksum(checksum) : null;
    let verification = null;
    if (status === 'done' && checksumAlgorithm) {
        const digest = digests[checksumAlgorithm.key];
        if (!digest) {
            verification = <Message kind='warning'>
                This file was not hashed with {checksumAlgorithm.label}. Use "Hash again" to check it.
            </Message>;
        } else if (digest === checksum) {
            verification = <Message kind='success' icon='check circle' title='Match'>
                The {checksumAlgorithm.label} of this file matches the checksum.
            </Message>;
        } else {
            verification = <Message kind='error' icon='warning circle' title='Mismatch'>
                The {checksumAlgorithm.label} of this file does NOT match the checksum.
            </Message>;
        }
    }

    const elapsed = status === 'done' ? ` in ${((finishedAt - startedAt) / 1000).toFixed(1)}s` : '';

    return <Panel data-testid='hash-file-result'>
        <Group justify='space-between' wrap='nowrap' align='flex-start'>
            <div style={{minWidth: 0}}>
                <Text fw={700} style={{wordBreak: 'break-all'}}>{file.name}</Text>
                <Text size='sm' c='dimmed'>{humanFileSize(file.size)}{elapsed}</Text>
            </div>
            <IconButton icon='close' label={`Remove ${file.name}`} onClick={() => onRemove(entry.id)}/>
        </Group>
        {progress && <div style={{marginTop: '0.5em'}}>{progress}</div>}
        {status === 'error' && <Message kind='error'>Could not hash this file: {error}</Message>}
        {status === 'done' && <Table>
            <Table.Body>
                {ALGORITHMS.filter(a => digests[a.key]).map(a =>
                    <Table.Row key={a.key}>
                        <Table.Cell style={{whiteSpace: 'nowrap', width: '1%'}}><b>{a.label}</b></Table.Cell>
                        <Table.Cell style={DIGEST_STYLE} data-testid={`digest-${a.key}`}>
                            {digests[a.key]}
                        </Table.Cell>
                        <Table.Cell style={{width: '1%'}}>
                            <IconButton icon='copy' label={`Copy ${a.label}`}
                                        onClick={() => copyDigest(digests[a.key])}/>
                        </Table.Cell>
                    </Table.Row>)}
            </Table.Body>
        </Table>}
        {verification}
    </Panel>
}

export function HashCalculator() {
    const [selected, setSelected] = React.useState(DEFAULT_ALGORITHMS);
    const [checksumText, setChecksumText] = React.useState('');
    const [entries, setEntries] = React.useState([]);
    // Ids of entries removed while queued or hashing; the hashing loop stops at its next chunk.
    const cancelled = React.useRef(new Set());
    // Id of the entry being hashed, so leaving the calculator can stop it.
    const inflight = React.useRef(null);
    React.useEffect(() => () => {
        if (inflight.current != null) {
            cancelled.current.add(inflight.current);
        }
    }, []);

    const checksum = normalizeChecksum(checksumText);
    const checksumAlgorithm = checksum ? algorithmForChecksum(checksum) : null;

    // The algorithms a new hash will use: those checked, plus the one needed to verify the checksum.
    const algorithmsToRun = checksumAlgorithm && !selected.includes(checksumAlgorithm.key)
        ? [...selected, checksumAlgorithm.key]
        : selected;

    const updateEntry = (id, changes) =>
        setEntries(prev => prev.map(e => e.id === id ? {...e, ...changes} : e));

    // Hash one file at a time, in the order they were dropped.  Hashing them in parallel would only
    // compete for the same disk and CPU.
    const active = entries.find(e => e.status === 'hashing');
    const next = entries.find(e => e.status === 'queued');
    React.useEffect(() => {
        if (active || !next) {
            return;
        }
        // Hash with the algorithms checked now, not when the file was dropped: the user may have changed
        // them while this file waited its turn.
        const {id, file} = next;
        const algorithms = algorithmsToRun.length > 0 ? algorithmsToRun : next.algorithms;
        inflight.current = id;
        updateEntry(id, {status: 'hashing', bytes: 0, startedAt: Date.now(), algorithms});
        hashFile(file, algorithms, {
            onProgress: bytes => updateEntry(id, {bytes}),
            isCancelled: () => cancelled.current.has(id),
        }).then(digests => {
            updateEntry(id, {status: 'done', digests, finishedAt: Date.now()});
        }).catch(e => {
            if (!(e instanceof HashCancelled)) {
                console.error(e);
                updateEntry(id, {status: 'error', error: e.message || String(e)});
            }
        }).finally(() => {
            if (inflight.current === id) {
                inflight.current = null;
            }
        });
        // Start a file only when the active or next file changes; a checkbox change must not restart one.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [active?.id, next?.id]);

    const addFiles = (files) => {
        const added = files.map(file => ({
            id: nextFileId++, file, status: 'queued', bytes: 0, digests: {}, algorithms: algorithmsToRun,
        }));
        setEntries(prev => [...prev, ...added]);
    }

    const removeEntry = (id) => {
        cancelled.current.add(id);
        setEntries(prev => prev.filter(e => e.id !== id));
    }

    const clearAll = () => {
        entries.forEach(e => cancelled.current.add(e.id));
        setEntries([]);
    }

    // Re-hash every file with the current algorithms (after checking another algorithm, or pasting a
    // checksum of a type that was not hashed).
    const hashAgain = () => {
        entries.forEach(e => cancelled.current.add(e.id));
        const requeued = entries.map(e => ({
            id: nextFileId++, file: e.file, status: 'queued', bytes: 0, digests: {}, algorithms: algorithmsToRun,
        }));
        setEntries(requeued);
    }

    const toggleAlgorithm = (key) => setSelected(prev => prev.includes(key)
        ? prev.filter(k => k !== key)
        : ALGORITHMS.map(a => a.key).filter(k => k === key || prev.includes(k)));

    const {getRootProps, getInputProps, isDragActive} = useDropzone({
        onDrop: addFiles, multiple: true, disabled: algorithmsToRun.length === 0,
    });

    let checksumHint = null;
    if (checksumText.trim() && !checksum) {
        checksumHint = 'Not a recognized checksum. Expected 8, 32, 40, 64, 96, or 128 hex characters.';
    } else if (checksumAlgorithm) {
        checksumHint = `Detected ${checksumAlgorithm.label}.`;
    }

    return <Stack>
        <Header as='h1'>Hash Calculator</Header>
        <Text>
            Calculate the checksums of files to verify a download or a copy is intact. Files are read
            in your browser and never leave this device.
        </Text>

        <Group>
            {ALGORITHMS.map(a => <Checkbox
                key={a.key}
                label={a.label}
                checked={selected.includes(a.key)}
                onChange={() => toggleAlgorithm(a.key)}
            />)}
        </Group>

        <TextInput
            label='Verify a checksum (optional)'
            placeholder='Paste the published checksum'
            value={checksumText}
            onChange={e => setChecksumText(e.target.value)}
            description={checksumHint}
            error={checksumText.trim() && !checksum ? true : undefined}
            styles={{input: {fontFamily: 'monospace'}}}
        />

        {/* The dropzone root needs a ref, which Panel does not forward. */}
        <div {...getRootProps()} data-testid='hash-dropzone'>
            <input {...getInputProps()} data-testid='hash-file-input'/>
            <Panel style={{
                cursor: algorithmsToRun.length === 0 ? 'not-allowed' : 'pointer',
                textAlign: 'center',
                ...(isDragActive ? {borderColor: 'var(--blue)', borderWidth: 2} : {}),
            }}>
                <Header as='h4' icon='file'>
                    {isDragActive ? 'Drop files to hash them' : 'Click here, or drop files here'}
                </Header>
            </Panel>
        </div>

        {algorithmsToRun.length === 0 && <Message kind='warning'>Check at least one algorithm.</Message>}

        {entries.length > 0 && <Group>
            <Button icon='redo' onClick={hashAgain} disabled={algorithmsToRun.length === 0}>Hash again</Button>
            <Button role='cancel' icon='trash' onClick={clearAll}>Clear</Button>
        </Group>}

        {entries.map(entry =>
            <FileResult key={entry.id} entry={entry} checksum={checksum} onRemove={removeEntry}/>)}
    </Stack>
}

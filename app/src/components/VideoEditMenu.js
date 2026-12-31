import React, {useEffect, useRef, useState} from 'react';
import {
    cancelJob, fetchTrimKeyframe, fetchVideoDownloadDefaults, generateVideoCaptions, getJob, transcodeVideo,
    trimVideo, updateVideo,
} from '../api';
import {SettingsContext} from '../contexts/contexts';
import {useWROLMode} from '../hooks/customHooks';
import {
    Button, Confirm, Group, Icon, Menu, Modal, Progress, Radio, Select, Stack, Status, Text, Textarea, TextInput,
    Toggle, toast,
} from './ui';
import {
    audioContainerForCodec,
    TRANSCODE_COPY,
    TRANSCODE_REMOVE_AUDIO,
    TRANSCODE_REMOVE_VIDEO,
    transcodeAudioCodecOptions,
    transcodeAudioContainerOptions,
    transcodeContainerOptions,
    transcodeVideoCodecOptions,
} from './Vars';

const JOB_POLL_MS = 2000;
// Consecutive failed polls before a Job is given up as lost (the API restarted and forgot it).
const JOB_POLL_MAX_FAILURES = 5;
export const FINISHED_STATUSES = ['complete', 'failed', 'cancelled'];
// ffprobe calls an embedded thumbnail a video stream.
const THUMBNAIL_CODECS = ['mjpeg', 'png', 'bmp', 'gif'];

export const isJobFinished = (job) => !!job && FINISHED_STATUSES.includes(job.status);

/** The codec names of a Video's real streams, from the `codec_names`/`codec_types` the API sends. */
export function currentCodecs(video) {
    const names = video?.codec_names || [];
    const types = video?.codec_types || [];
    const video_ = names.filter((name, i) => types[i] === 'video' && !THUMBNAIL_CODECS.includes(name));
    const audio = names.filter((name, i) => types[i] === 'audio');
    return {video: video_, audio};
}

/**
 * The transcode target implied by the user's ordered codec preferences: the first preferred codec
 * that ffmpeg can produce (the same rule the downloader uses).  `copy` when none can be.
 */
export function preferredTarget(preferences, options) {
    const producible = options.map(i => i.value).filter(i => i !== TRANSCODE_COPY);
    for (const codec of preferences || []) {
        if (producible.includes(codec)) {
            return codec;
        }
    }
    return TRANSCODE_COPY;
}

/** The container of a video (or audio) file, when it is one ffmpeg can write for us. */
export function currentContainer(video) {
    const suffix = String(video?.video_path || '').split('.').pop().toLowerCase();
    const known = [...transcodeContainerOptions, ...transcodeAudioContainerOptions];
    return known.some(i => i.value === suffix) ? suffix : null;
}

/**
 * The container to offer for the chosen codecs: audio-only output gets the natural container of
 * the audio codec that will be in it (the target, or the source's when copied); output with video
 * keeps the file's own container when possible.
 */
export function containerFor({audioOutput, audioCodec, video}) {
    if (audioOutput) {
        const codec = audioCodec !== TRANSCODE_COPY ? audioCodec : currentCodecs(video).audio[0];
        return audioContainerForCodec(codec);
    }
    const current = currentContainer(video);
    return transcodeContainerOptions.some(i => i.value === current) ? current : 'mp4';
}

/**
 * The video codec choices: Remove video is withdrawn once the audio is being removed (nothing
 * would remain).
 */
export function videoCodecOptionsFor({removeAudio}) {
    return removeAudio ? transcodeVideoCodecOptions.filter(i => i.value !== TRANSCODE_REMOVE_VIDEO)
        : transcodeVideoCodecOptions;
}

/**
 * The audio codec choices: Remove audio is only for a video whose video stream is kept; an audio
 * file has nothing else, and removing the video already chose the audio as the result.
 */
export function audioCodecOptionsFor({audioOnly, removeVideo}) {
    return (audioOnly || removeVideo) ? transcodeAudioCodecOptions.filter(i => i.value !== TRANSCODE_REMOVE_AUDIO)
        : transcodeAudioCodecOptions;
}

/**
 * The codec pair after one select changes.  Both streams can never be removed (nothing would
 * remain): choosing Remove for one stream puts the other back to Keep.
 */
export function chooseCodecs({videoCodec, audioCodec}, {video, audio}) {
    let nextVideo = video !== undefined ? (video || TRANSCODE_COPY) : videoCodec;
    let nextAudio = audio !== undefined ? (audio || TRANSCODE_COPY) : audioCodec;
    if (nextVideo === TRANSCODE_REMOVE_VIDEO && nextAudio === TRANSCODE_REMOVE_AUDIO) {
        if (video !== undefined) {
            nextAudio = TRANSCODE_COPY;
        } else {
            nextVideo = TRANSCODE_COPY;
        }
    }
    return {videoCodec: nextVideo, audioCodec: nextAudio};
}

const statusKind = (status) => {
    if (status === 'complete') return 'complete';
    if (status === 'running') return 'active';
    if (status === 'failed' || status === 'cancelled') return 'failed';
    return 'pending';
}

/**
 * Poll a Job until it finishes; `onFinished(job)` is called once.  A failed request is retried;
 * a 404 (the API restarted and forgot its Jobs) or `JOB_POLL_MAX_FAILURES` failures in a row stop
 * the polling and call `onLost(error)` instead.
 */
export function useJob(jobId, onFinished, onLost) {
    const [job, setJob] = useState(null);
    const onFinishedRef = useRef(onFinished);
    const onLostRef = useRef(onLost);
    onFinishedRef.current = onFinished;
    onLostRef.current = onLost;

    useEffect(() => {
        setJob(null);
        if (!jobId) {
            return;
        }
        let stopped = false;
        let timer = null;
        let failures = 0;

        const poll = async () => {
            let latest = null;
            try {
                latest = await getJob(jobId);
                failures = 0;
            } catch (e) {
                console.error(e);
                failures += 1;
                if (!stopped && (e?.status === 404 || failures >= JOB_POLL_MAX_FAILURES)) {
                    if (onLostRef.current) onLostRef.current(e);
                    return;
                }
            }
            if (stopped) return;
            if (latest) {
                setJob(latest);
                if (isJobFinished(latest)) {
                    if (onFinishedRef.current) onFinishedRef.current(latest);
                    return;
                }
            }
            timer = window.setTimeout(poll, JOB_POLL_MS);
        };

        poll();
        return () => {
            stopped = true;
            clearTimeout(timer);
        };
    }, [jobId]);

    const cancel = async () => {
        const latest = await cancelJob(jobId);
        setJob(latest);
        return latest;
    };

    return {job, cancel};
}

/** Progress, status and log tail of one Job. */
export function JobProgress({job, onCancel}) {
    const [cancelling, setCancelling] = useState(false);

    const handleCancel = async () => {
        setCancelling(true);
        try {
            await onCancel();
        } catch (e) {
            console.error(e);
        } finally {
            setCancelling(false);
        }
    };

    if (!job) {
        return <Progress indeterminate showPercent={false} label='Starting...'/>;
    }

    const finished = isJobFinished(job);
    const percent = job.progress ?? 0;
    const logTail = (job.log || []).slice(-8);

    return <Stack gap='sm'>
        <Group justify='space-between' wrap='wrap'>
            <Status kind={statusKind(job.status)}>{job.status}</Status>
            {!finished && onCancel && <Button
                role='danger'
                size='small'
                icon='stop'
                onClick={handleCancel}
                loading={cancelling}
                disabled={cancelling || job.cancel_requested}
            >
                {job.cancel_requested ? 'Cancelling...' : 'Cancel'}
            </Button>}
        </Group>
        <Progress
            percent={percent}
            indeterminate={!finished && job.progress === null}
            color={job.status === 'failed' ? 'red' : job.status === 'complete' ? 'green' : 'blue'}
        />
        {job.error && <Text c='var(--danger)' size='sm'>{job.error}</Text>}
        {logTail.length > 0 && <pre
            data-testid='job-log'
            style={{
                margin: 0,
                maxHeight: '10em',
                overflow: 'auto',
                fontSize: '0.75em',
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-all',
                background: 'var(--surface-2, var(--surface))',
                padding: '0.5em',
                borderRadius: 'var(--radius, 4px)',
            }}
        >{logTail.join('\n')}</pre>}
    </Stack>
}

/**
 * Choose target codecs for one Video and queue the transcode Job (`onQueued(jobId)`), or show the
 * given `job`.  The selects start at the user's preferred codecs from the Videos settings.
 */
export function TranscodeModal({
                                   open, onClose, fileGroupId, video, audioOnly = false, job, jobId, onQueued,
                                   onCancelJob,
                               }) {
    const wrolModeEnabled = useWROLMode();
    const [videoCodec, setVideoCodec] = useState(TRANSCODE_COPY);
    const [audioCodec, setAudioCodec] = useState(TRANSCODE_COPY);
    const [container, setContainer] = useState('mp4');
    const [fragmented, setFragmented] = useState(false);
    const [defaultsLoaded, setDefaultsLoaded] = useState(false);
    const [submitting, setSubmitting] = useState(false);

    const current = currentCodecs(video);
    const removeVideo = videoCodec === TRANSCODE_REMOVE_VIDEO;
    const removeAudio = !audioOnly && !removeVideo && audioCodec === TRANSCODE_REMOVE_AUDIO;
    // An audio file has no video stream to keep or remove; removing the video makes an audio file.
    const audioOutput = audioOnly || removeVideo;

    useEffect(() => {
        if (!open) {
            return;
        }
        setDefaultsLoaded(false);
        setFragmented(false);
        let stale = false;
        const load = async () => {
            let nextVideo = TRANSCODE_COPY;
            let nextAudio = TRANSCODE_COPY;
            try {
                const defaults = await fetchVideoDownloadDefaults();
                if (stale) return;
                nextVideo = audioOnly ? TRANSCODE_COPY
                    : preferredTarget(defaults?.video_codecs, transcodeVideoCodecOptions);
                nextAudio = preferredTarget(defaults?.audio_codecs, transcodeAudioCodecOptions);
            } catch (e) {
                console.error(e);
            } finally {
                if (!stale) {
                    setVideoCodec(nextVideo);
                    setAudioCodec(nextAudio);
                    setContainer(containerFor({audioOutput: audioOnly, audioCodec: nextAudio, video}));
                    setDefaultsLoaded(true);
                }
            }
        };
        load();
        return () => {
            stale = true;
        };
    }, [open]);

    // `chooseCodecs` keeps Remove video and Remove audio from ever being chosen together; the
    // other select also withdraws its Remove option (see `videoCodecOptionsFor`/`audioCodecOptionsFor`).
    const applyCodecs = (change) => {
        const next = chooseCodecs({videoCodec, audioCodec}, change);
        setVideoCodec(next.videoCodec);
        setAudioCodec(next.audioCodec);
        setContainer(containerFor({
            audioOutput: audioOnly || next.videoCodec === TRANSCODE_REMOVE_VIDEO, audioCodec: next.audioCodec, video,
        }));
    };
    const changeVideoCodec = (value) => applyCodecs({video: value});
    const changeAudioCodec = (value) => applyCodecs({audio: value});

    const remuxOnly = !removeVideo && !removeAudio && videoCodec === TRANSCODE_COPY && audioCodec === TRANSCODE_COPY;
    const sameContainer = container === currentContainer(video);
    const containerOptions = audioOutput ? transcodeAudioContainerOptions : transcodeContainerOptions;
    // Fragments are an mp4 concept (m4a is an mp4).
    const canFragment = container === 'mp4' || container === 'm4a';

    const handleStart = async () => {
        setSubmitting(true);
        try {
            const id = await transcodeVideo(fileGroupId, {
                video_codec: videoCodec === TRANSCODE_COPY ? null : videoCodec,
                audio_codec: audioCodec === TRANSCODE_COPY || (removeVideo && audioCodec === TRANSCODE_REMOVE_AUDIO)
                    ? null : audioCodec,
                container,
                fragmented: canFragment && fragmented,
            });
            onQueued(id);
        } catch (e) {
            // transcodeVideo already toasted.
            console.error(e);
        } finally {
            setSubmitting(false);
        }
    };

    const describe = (codecs) => codecs.length ? codecs.join(', ') : 'unknown';
    const showJob = !!jobId;

    let hint = null;
    if (defaultsLoaded && removeVideo) {
        hint = `The video stream is removed; the result is an audio file (.${container}).  `
            + (audioCodec === TRANSCODE_COPY ? 'The audio is copied without re-encoding.' : `The audio is converted to ${audioCodec}.`);
    } else if (defaultsLoaded && removeAudio) {
        hint = `The audio stream is removed; the result is a silent video (.${container}).  `
            + (videoCodec === TRANSCODE_COPY ? 'The video is copied without re-encoding.' : `The video is converted to ${videoCodec}.`);
    } else if (defaultsLoaded && remuxOnly) {
        const kept = audioOnly ? 'The audio is kept' : 'Both streams are kept';
        if (sameContainer && canFragment && fragmented) {
            hint = `${kept}: the file is rewritten as-is in fragments (a quick remux, no quality loss).`;
        } else if (sameContainer) {
            hint = `${kept}: the file is rewritten as-is` + (canFragment
                ? ' with fast start (moves the index to the front for quicker playback start).' : '.');
        } else {
            hint = `${kept}: only the container changes to ${container} (a quick remux, no quality loss).`;
        }
    }
    const buttonLabel = removeVideo ? 'Extract Audio' : removeAudio ? 'Remove Audio' : remuxOnly ? 'Remux' : 'Transcode';

    return <Modal open={open} onClose={onClose} size='small'>
        <Modal.Header>{audioOnly ? 'Transcode Audio' : 'Transcode Video'}</Modal.Header>
        <Modal.Content>
            <Stack gap='md'>
                <Text size='sm' c='var(--muted)'>
                    {audioOnly
                        ? `Current codec: audio ${describe(current.audio)}.  `
                        : `Current codecs: video ${describe(current.video)}, audio ${describe(current.audio)}.  `}
                    Streams set to Keep are copied without re-encoding.  Transcoding is slow and slightly
                    reduces quality; the original file is replaced when it finishes.
                </Text>
                {!showJob && <>
                    {!audioOnly && <Select
                        label='Video codec'
                        data={videoCodecOptionsFor({removeAudio})}
                        value={videoCodec}
                        onChange={changeVideoCodec}
                        disabled={!defaultsLoaded}
                        allowDeselect={false}
                    />}
                    <Select
                        label='Audio codec'
                        data={audioCodecOptionsFor({audioOnly, removeVideo})}
                        value={audioCodec}
                        onChange={changeAudioCodec}
                        disabled={!defaultsLoaded}
                        allowDeselect={false}
                    />
                    <Select
                        label='Container'
                        data={containerOptions}
                        value={container}
                        onChange={value => setContainer(value || containerOptions[0].value)}
                        disabled={!defaultsLoaded}
                        allowDeselect={false}
                    />
                    {canFragment && <Toggle
                        label={`Fragmented (for very long ${audioOutput ? 'audio' : 'videos'})`}
                        checked={fragmented}
                        onChange={e => setFragmented(e.currentTarget.checked)}
                        disabled={!defaultsLoaded}
                        info='Splits the index into fragments instead of one block at the front.  A video many
                         hours long then starts and seeks quickly on phones, which otherwise must download the
                         whole index first.'
                    />}
                    {hint && <Text size='sm' c='var(--muted)'>{hint}</Text>}
                </>}
                {showJob && <JobProgress job={job} onCancel={onCancelJob}/>}
            </Stack>
        </Modal.Content>
        <Modal.Actions>
            <Button role='cancel' onClick={onClose}>{showJob ? 'Close' : 'Cancel'}</Button>
            {!showJob && <Button
                role='primary'
                icon='film'
                onClick={handleStart}
                loading={submitting}
                disabled={submitting || !defaultsLoaded || !!wrolModeEnabled}
            >
                {buttonLabel}
            </Button>}
        </Modal.Actions>
    </Modal>
}

export const TRIM_START = 'start';
export const TRIM_END = 'end';
// Less than this removed is not worth rewriting the file for; the API refuses it too (MINIMUM_TRIM_SECONDS in
// modules/videos/trim.py).
export const MINIMUM_TRIM_SECONDS = 1;
// Capturing a frame gives up after this long (a slow drive, a file the browser cannot decode).
const FRAME_CAPTURE_TIMEOUT_MS = 15000;
// The widest frame drawn for the preview; the modal is never wider.
const FRAME_CAPTURE_MAX_WIDTH = 640;

/** A play position like 1:02:03.4 (hours only when needed, always tenths). */
export function formatPlayTime(seconds) {
    if (seconds == null || !isFinite(seconds) || seconds < 0) {
        return '-';
    }
    const tenths = Math.round(seconds * 10);
    const hours = Math.floor(tenths / 36000);
    const minutes = Math.floor((tenths % 36000) / 600);
    const secs = Math.floor((tenths % 600) / 10);
    const fraction = tenths % 10;
    const mm = hours ? String(minutes).padStart(2, '0') : String(minutes);
    return `${hours ? `${hours}:` : ''}${mm}:${String(secs).padStart(2, '0')}.${fraction}`;
}

/** Remove the start before the halfway point, the end after it. */
export const defaultTrimMode = (position, duration) =>
    duration && position > duration / 2 ? TRIM_END : TRIM_START;

/**
 * What a trim would do: where the file will be cut, what is removed and what remains, or why it
 * cannot be trimmed there.  `keyframe` is where a start trim really begins (null while unknown:
 * the paused position stands in for it).
 */
export function describeTrim({mode, position, keyframe, duration}) {
    if (mode === TRIM_START) {
        const cutAt = keyframe ?? position;
        if (!(cutAt > 0)) {
            return {cutAt, removed: 0, remaining: duration, error: 'There is nothing before this point to remove.'};
        }
        if (cutAt < MINIMUM_TRIM_SECONDS) {
            return {cutAt, removed: cutAt, remaining: duration, error: 'Less than a second would be removed.'};
        }
        return {cutAt, removed: cutAt, remaining: duration ? duration - cutAt : null, error: null};
    }
    if (!(position > 0)) {
        return {cutAt: position, removed: duration, remaining: 0, error: 'Removing everything after the start would leave nothing.'};
    }
    if (!duration || position > duration - MINIMUM_TRIM_SECONDS) {
        return {cutAt: position, removed: 0, remaining: position, error: 'There is nothing after this point to remove.'};
    }
    return {cutAt: position, removed: duration - position, remaining: position, error: null};
}

/**
 * Draw the frame of `src` at `seconds` as a JPEG data URL, using a hidden <video> so the player
 * itself does not move.  Resolves null when the frame cannot be drawn.
 */
export function captureFrame(src, seconds, {timeout = FRAME_CAPTURE_TIMEOUT_MS} = {}) {
    return new Promise((resolve) => {
        const video = document.createElement('video');
        let timer = null;
        const finish = (result) => {
            clearTimeout(timer);
            video.removeAttribute('src');
            video.load();
            resolve(result);
        };
        timer = setTimeout(() => finish(null), timeout);
        video.muted = true;
        video.preload = 'auto';
        video.onerror = () => finish(null);
        video.onloadedmetadata = () => {
            // A hair past the keyframe, so rounding never lands on the frame before it.
            video.currentTime = Math.min(seconds + 0.001, video.duration || seconds);
        };
        video.onseeked = () => {
            try {
                const scale = Math.min(1, FRAME_CAPTURE_MAX_WIDTH / (video.videoWidth || FRAME_CAPTURE_MAX_WIDTH));
                const canvas = document.createElement('canvas');
                canvas.width = Math.round(video.videoWidth * scale);
                canvas.height = Math.round(video.videoHeight * scale);
                if (!canvas.width || !canvas.height) {
                    finish(null);
                    return;
                }
                canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
                finish(canvas.toDataURL('image/jpeg', 0.85));
            } catch (e) {
                console.error(e);
                finish(null);
            }
        };
        video.src = src;
    });
}

/**
 * Remove the start or the end of a Video at the position the player was paused at.  The streams
 * are copied, not re-encoded, so a trimmed start must begin on a keyframe: the one at or before the
 * paused position, which keeps a moment more rather than cutting into what the user chose to keep.
 */
export function TrimModal({
                              open, onClose, fileGroupId, position, duration, src, audioOnly = false, job, jobId,
                              onQueued, onCancelJob,
                          }) {
    const wrolModeEnabled = useWROLMode();
    // The user's choice; until they make one, the default for where the player was paused.
    const [chosenMode, setMode] = useState(null);
    const mode = chosenMode || defaultTrimMode(position, duration);
    // undefined: still looking; null: the keyframe could not be found.
    const [keyframe, setKeyframe] = useState(undefined);
    const [frame, setFrame] = useState(undefined);
    const [submitting, setSubmitting] = useState(false);
    const [confirming, setConfirming] = useState(false);

    useEffect(() => {
        if (!open) {
            setMode(null);
            setConfirming(false);
        }
    }, [open]);

    useEffect(() => {
        if (!open || mode !== TRIM_START || jobId) {
            return;
        }
        let stale = false;
        setKeyframe(undefined);
        fetchTrimKeyframe(fileGroupId, position)
            .then(seconds => !stale && setKeyframe(seconds))
            .catch(e => {
                console.error(e);
                if (!stale) setKeyframe(null);
            });
        return () => {
            stale = true;
        };
    }, [open, mode, position, fileGroupId]);

    const finding = mode === TRIM_START && keyframe === undefined;
    const trim = describeTrim({mode, position, keyframe: mode === TRIM_START ? keyframe : null, duration});

    useEffect(() => {
        if (!open || audioOnly || finding || jobId) {
            return;
        }
        if (!src) {
            setFrame(null);
            return;
        }
        let stale = false;
        setFrame(undefined);
        captureFrame(src, trim.cutAt).then(image => !stale && setFrame(image));
        return () => {
            stale = true;
        };
    }, [open, src, audioOnly, finding, trim.cutAt]);

    const handleTrim = async () => {
        setSubmitting(true);
        try {
            const id = await trimVideo(fileGroupId, mode === TRIM_START ? {start: trim.cutAt} : {end: trim.cutAt});
            onQueued(id);
        } catch (e) {
            // trimVideo already toasted.
            console.error(e);
        } finally {
            setSubmitting(false);
            setConfirming(false);
        }
    };

    const showJob = !!jobId;
    const noun = audioOnly ? 'audio' : 'video';

    let summary;
    if (finding) {
        summary = 'Finding the keyframe...';
    } else if (trim.error) {
        summary = trim.error;
    } else if (mode === TRIM_START) {
        const before = position - trim.cutAt;
        summary = <>
            The {noun} will start at <b>{formatPlayTime(trim.cutAt)}</b>
            {keyframe === null
                ? ' (the exact keyframe will be found when trimming).'
                : before >= 0.05 ? `, the keyframe ${formatPlayTime(before)} before where you paused.` : '.'}
            {' '}Removes the first {formatPlayTime(trim.removed)}; {formatPlayTime(trim.remaining)} remains.
        </>;
    } else {
        summary = <>
            The {noun} will end at <b>{formatPlayTime(trim.cutAt)}</b>.
            {' '}Removes the last {formatPlayTime(trim.removed)}; {formatPlayTime(trim.remaining)} remains.
        </>;
    }

    let preview = null;
    if (!audioOnly) {
        if (frame) {
            preview = <img src={frame} alt={`Frame at ${formatPlayTime(trim.cutAt)}`}
                           style={{width: '100%', borderRadius: 'var(--radius)', display: 'block'}}/>;
        } else if (frame === undefined || finding) {
            preview = <Progress indeterminate showPercent={false} label='Loading the frame...'/>;
        } else {
            preview = <Text size='sm' c='var(--muted)'>The frame could not be shown.</Text>;
        }
    }

    return <Modal open={open} onClose={onClose} size='small'>
        <Modal.Header>{audioOnly ? 'Trim Audio' : 'Trim Video'}</Modal.Header>
        <Modal.Content>
            <Stack gap='md'>
                {!showJob && <>
                    <Text size='sm'>Paused at <b>{formatPlayTime(position)}</b> of {formatPlayTime(duration)}.</Text>
                    <Radio.Group value={mode} onChange={setMode}>
                        <Group gap='lg'>
                            <Radio value={TRIM_START} label='Remove before this'/>
                            <Radio value={TRIM_END} label='Remove after this'/>
                        </Group>
                    </Radio.Group>
                    {preview}
                    <Text size='sm' c={trim.error ? 'var(--danger)' : undefined}>{summary}</Text>
                    <Text size='sm' c='var(--muted)'>
                        The streams are copied, not re-encoded.  The original file is replaced; this cannot
                        be undone.
                    </Text>
                    {wrolModeEnabled && <Text size='sm' c='var(--danger)'>
                        Videos cannot be trimmed while WROL Mode is enabled.
                    </Text>}
                </>}
                {showJob && <JobProgress job={job} onCancel={onCancelJob}/>}
            </Stack>
        </Modal.Content>
        <Modal.Actions>
            <Button role='cancel' style={{marginRight: 'auto'}} onClick={onClose}>
                {showJob ? 'Close' : 'Cancel'}
            </Button>
            {!showJob && <Button
                role='primary'
                icon='cut'
                onClick={() => setConfirming(true)}
                loading={submitting}
                disabled={submitting || finding || !!trim.error || !!wrolModeEnabled}
            >
                Trim
            </Button>}
        </Modal.Actions>
        <Confirm
            open={confirming}
            title={audioOnly ? 'Trim audio?' : 'Trim video?'}
            confirmLabel='Trim'
            destructive
            loading={submitting}
            onConfirm={handleTrim}
            onCancel={() => setConfirming(false)}
        >
            {mode === TRIM_START
                ? `Remove the first ${formatPlayTime(trim.removed)} of this ${noun}?`
                : `Remove the last ${formatPlayTime(trim.removed)} of this ${noun}?`}
            {'  '}The original file is replaced; this cannot be undone.
        </Confirm>
    </Modal>
}

/**
 * Have the Worker transcribe one Video with Whisper and queue the Job (`onQueued(jobId)`), or show the given
 * `job`.  A Video that has captions keeps them: nothing can be queued.
 */
export function CaptionsModal({open, onClose, fileGroupId, hasCaptions = false, job, jobId, onQueued, onCancelJob}) {
    const wrolModeEnabled = useWROLMode();
    const [language, setLanguage] = useState('');
    const [submitting, setSubmitting] = useState(false);
    const showJob = !!jobId;

    useEffect(() => {
        if (!open) {
            setLanguage('');
        }
    }, [open]);

    const handleGenerate = async () => {
        setSubmitting(true);
        try {
            const id = await generateVideoCaptions(fileGroupId, {language: language.trim().toLowerCase() || null});
            onQueued(id);
        } catch (e) {
            // `generateVideoCaptions` told the user why.
            console.error(e);
        } finally {
            setSubmitting(false);
        }
    };

    return <Modal open={open} onClose={onClose} closeIcon size='large'>
        <Modal.Header>Generate Captions</Modal.Header>
        <Modal.Content>
            <Stack gap='md'>
                {!showJob && <>
                    <Text size='sm'>
                        The Worker listens to this video with Whisper and writes what is said as captions beside
                        it.  The video itself is not changed.
                    </Text>
                    <TextInput
                        label='Language (optional)'
                        description='A code such as en, es or de.  Leave empty to have it detected.'
                        value={language}
                        maxLength={3}
                        disabled={submitting || hasCaptions}
                        onChange={e => setLanguage(e.target.value)}
                    />
                    {hasCaptions && <Text size='sm' c='var(--danger)'>
                        This video already has captions; they are never replaced.
                    </Text>}
                    {wrolModeEnabled && <Text size='sm' c='var(--danger)'>
                        Captions cannot be generated while WROL Mode is enabled.
                    </Text>}
                </>}
                {showJob && <JobProgress job={job} onCancel={onCancelJob}/>}
            </Stack>
        </Modal.Content>
        <Modal.Actions>
            <Button role='cancel' style={{marginRight: 'auto'}} onClick={onClose}>
                {showJob ? 'Close' : 'Cancel'}
            </Button>
            {!showJob && <Button
                role='primary'
                icon='closed captioning'
                onClick={handleGenerate}
                loading={submitting}
                disabled={submitting || hasCaptions || !!wrolModeEnabled}
            >
                Generate
            </Button>}
        </Modal.Actions>
    </Modal>
}

/**
 * Edit a Video's details.  The change is written to the Video's info json, so it survives a
 * refresh; a re-download of the Video's metadata will overwrite it.
 */
export function EditVideoModal({open, onClose, fileGroupId, videoFile, description: currentDescription, onSaved}) {
    const wrolModeEnabled = useWROLMode();
    const [title, setTitle] = useState('');
    const [description, setDescription] = useState('');
    const [saving, setSaving] = useState(false);
    // The description last copied into the textarea; the user has typed when the field differs.
    const syncedDescription = useRef('');

    useEffect(() => {
        if (open) {
            // Start from the current details on every open, discarding an abandoned edit.
            setTitle(videoFile?.title || '');
            setDescription(currentDescription || '');
            syncedDescription.current = currentDescription || '';
        }
    }, [open, videoFile?.title]);

    useEffect(() => {
        // The description may still be loading when the dialog opens (null), and it is refetched
        // after a save.  Adopt what arrives only while the user has not typed, so a draft written
        // over the placeholder is never wiped by the empty or failed value that follows it.
        if (open && currentDescription != null && description === syncedDescription.current) {
            setDescription(currentDescription);
            syncedDescription.current = currentDescription;
        }
    }, [currentDescription]);

    const trimmed = title.trim();
    const titleChanged = trimmed !== (videoFile?.title || '');
    const descriptionChanged = description !== (currentDescription || '');
    const unchanged = !titleChanged && !descriptionChanged;

    const handleSave = async () => {
        setSaving(true);
        try {
            // Send only what changed, so an untouched field is never rewritten.
            const changes = {};
            if (titleChanged) changes.title = trimmed;
            if (descriptionChanged) changes.description = description;
            const updated = await updateVideo(fileGroupId, changes);
            toast({type: 'success', title: 'Saved', description: 'The video was updated.', time: 3000});
            if (onSaved) await onSaved(updated);
            onClose();
        } catch (e) {
            // updateVideo already toasted.
            console.error(e);
        } finally {
            setSaving(false);
        }
    };

    return <Modal open={open} onClose={onClose} size='small'>
        <Modal.Header>Edit Video</Modal.Header>
        <Modal.Content>
            {/* No submit-on-Enter: Enter belongs to the description's new lines. */}
            <form onSubmit={e => e.preventDefault()}>
                <TextInput
                    label='Title'
                    value={title}
                    onChange={e => setTitle(e.currentTarget.value)}
                    error={!trimmed ? 'A title is required' : null}
                    data-autofocus
                />
                <Textarea
                    label='Description'
                    value={description}
                    onChange={e => setDescription(e.currentTarget.value)}
                    autosize
                    minRows={4}
                    maxRows={14}
                    mt='sm'
                />
                <Text size='sm' c='var(--muted)' mt='sm'>
                    Saved to the video's info json.  Refreshing the video from its source will replace it.
                </Text>
                {wrolModeEnabled && <Text size='sm' c='var(--danger)' mt='sm'>
                    Videos cannot be edited while WROL Mode is enabled.
                </Text>}
            </form>
        </Modal.Content>
        <Modal.Actions>
            <Button role='cancel' onClick={onClose}>Cancel</Button>
            <Button
                role='save'
                icon='save'
                onClick={handleSave}
                loading={saving}
                disabled={saving || !trimmed || unchanged || !!wrolModeEnabled}
            >
                Save
            </Button>
        </Modal.Actions>
    </Modal>
}

const JOB_LABELS = {transcode: 'Transcode', trim: 'Trim', captions: 'Captions'};

/**
 * The "Edit" dropdown on the Video page: Edit, Refresh, Transcode, Trim, Generate Captions (when a
 * Worker is configured), Delete.  Holds this video's one active Job (a transcode, a trim, or
 * captions, never two); `onTranscodeComplete` fires when one finishes, whether or not its modal is open.  `playerRef` is the page's <video>/<audio>,
 * whose paused position is where a trim cuts.
 */
export function VideoEditMenu({
                                  videoFile, video, description, onRefresh, onTranscodeComplete, onDelete, onSaved,
                                  playerRef = null, initialJobId = null, initialJobKind = 'transcode',
                              }) {
    const wrolModeEnabled = useWROLMode();
    // Captions are generated by a Worker; with none configured there is nothing to offer.
    const {settings} = React.useContext(SettingsContext) || {};
    const hasWorker = !!settings?.worker_url;
    const [editOpen, setEditOpen] = useState(false);
    const [transcodeOpen, setTranscodeOpen] = useState(false);
    const [captionsOpen, setCaptionsOpen] = useState(false);
    // The player's position, length and source when Trim was chosen; null while closed.
    const [trimAt, setTrimAt] = useState(null);
    const [refreshing, setRefreshing] = useState(false);
    const [deleteOpen, setDeleteOpen] = useState(false);
    const [deleting, setDeleting] = useState(false);
    // `initialJobId`: resume watching a Job already queued for this video (tests use it too).
    const [jobId, setJobId] = useState(initialJobId);
    const [jobKind, setJobKind] = useState(initialJobKind);
    const jobLabel = JOB_LABELS[jobKind];
    const jobModalOpen = transcodeOpen || !!trimAt || captionsOpen;

    const handleJobFinished = (finished) => {
        const warnings = finished.result?.warnings || [];
        if (finished.status === 'complete' && warnings.length) {
            // The work is done (a trimmed file has replaced the original), but something after it was not.
            toast({
                type: 'warning', title: `${jobLabel} complete, with problems`, time: 15000,
                description: `${finished.description}: ${warnings.join('  ')}`,
            });
            if (onTranscodeComplete) onTranscodeComplete(finished);
        } else if (finished.status === 'complete') {
            toast({type: 'success', title: `${jobLabel} complete`, description: finished.description, time: 5000});
            if (onTranscodeComplete) onTranscodeComplete(finished);
        } else if (finished.status === 'failed') {
            toast({
                type: 'error', title: `${jobLabel} failed`, time: 10000,
                description: `${finished.description}: ${finished.error || 'unknown error'}.`
                    + (jobKind === 'captions' ? '' : '  The original file was kept.'),
            });
        } else if (finished.status === 'cancelled') {
            const kept = jobKind === 'trim'
                ? '  If the trimmed file had already replaced the original, the trim was kept and finished.' : '';
            toast({type: 'info', title: `${jobLabel} cancelled`, description: kept ? `${finished.description}.${kept}`
                    : finished.description, time: kept ? 10000 : 5000});
            // A trim cancelled after it replaced the file still changed it.
            if (kept && onTranscodeComplete) onTranscodeComplete(finished);
        }
        if (!jobModalOpen) {
            // Nobody is looking at the result; make room for the next Job.
            setJobId(null);
        }
    };
    const handleJobLost = (error) => {
        toast({
            type: 'warning', title: `Lost track of the ${jobLabel.toLowerCase()}`, time: 10000,
            description: 'The job is no longer known (the API may have restarted).  Check the file before trying again.',
        });
        setJobId(null);
        setTranscodeOpen(false);
        setTrimAt(null);
        setCaptionsOpen(false);
    };
    const {job, cancel} = useJob(jobId, handleJobFinished, handleJobLost);

    // Another video: its transcodes are its own.
    const firstVideoId = useRef(videoFile?.id);
    useEffect(() => {
        if (videoFile?.id !== firstVideoId.current) {
            firstVideoId.current = videoFile?.id;
            setJobId(null);
        }
    }, [videoFile?.id]);

    const handleJobModalClose = () => {
        setTranscodeOpen(false);
        setTrimAt(null);
        setCaptionsOpen(false);
        if (isJobFinished(job)) {
            setJobId(null);
        }
    };

    const queueJob = (kind) => (id) => {
        setJobKind(kind);
        setJobId(id);
    };

    const handleTrimOpen = () => {
        // Read at the click, not while rendering: a trim remounts the player (see VideoPlayer's `key`), so an
        // element read earlier may be one that is no longer on the page.
        const player = playerRef?.current;
        if (!player) return;
        // Stop where the user is, so the frame they chose is the one the modal describes.
        player.pause();
        setTrimAt({
            position: player.currentTime,
            duration: player.duration || video?.file_group?.length || videoFile?.length || null,
            src: player.currentSrc,
        });
    };

    const handleDelete = async () => {
        setDeleting(true);
        try {
            await onDelete();
            setDeleteOpen(false);
        } finally {
            setDeleting(false);
        }
    };

    const handleRefresh = async () => {
        setRefreshing(true);
        try {
            await onRefresh();
        } finally {
            setRefreshing(false);
        }
    };

    const isVideo = !!videoFile?.mimetype?.startsWith('video/');
    const isAudio = !!videoFile?.mimetype?.startsWith('audio/');
    const working = !!jobId && !isJobFinished(job);
    const transcoding = working && jobKind === 'transcode';
    const trimming = working && jobKind === 'trim';
    const captioning = working && jobKind === 'captions';
    const hasCaptions = (video?.caption_files || []).length > 0;

    return <>
        <Menu position='bottom-start' withinPortal>
            <Menu.Target>
                <Button color='yellow' icon='edit' iconAfter='dropdown' loading={refreshing}>Edit</Button>
            </Menu.Target>
            <Menu.Dropdown>
                <Menu.Item
                    leftSection={<Icon name='edit'/>}
                    onClick={() => setEditOpen(true)}
                    disabled={!!wrolModeEnabled}
                >
                    Edit...
                </Menu.Item>
                <Menu.Item
                    leftSection={<Icon name='refresh'/>}
                    onClick={handleRefresh}
                    disabled={!videoFile?.url || !!wrolModeEnabled || refreshing}
                >
                    Refresh
                </Menu.Item>
                <Menu.Item
                    leftSection={<Icon name='film'/>}
                    onClick={() => setTranscodeOpen(true)}
                    disabled={!(isVideo || isAudio) || trimming || captioning || (!!wrolModeEnabled && !transcoding)}
                >
                    {transcoding ? 'Transcoding...' : 'Transcode...'}
                </Menu.Item>
                <Menu.Item
                    leftSection={<Icon name='cut'/>}
                    onClick={trimming ? () => setTrimAt(trimAt || {}) : handleTrimOpen}
                    disabled={!(isVideo || isAudio) || !playerRef || transcoding || captioning
                        || (!!wrolModeEnabled && !trimming)}
                >
                    {trimming ? 'Trimming...' : 'Trim...'}
                </Menu.Item>
                {hasWorker && <Menu.Item
                    leftSection={<Icon name='closed captioning'/>}
                    onClick={() => setCaptionsOpen(true)}
                    disabled={!(isVideo || isAudio) || transcoding || trimming
                        || (!!wrolModeEnabled && !captioning)}
                >
                    {captioning ? 'Generating Captions...' : 'Generate Captions...'}
                </Menu.Item>}
                <Menu.Divider/>
                <Menu.Item
                    color='var(--danger)'
                    leftSection={<Icon name='trash'/>}
                    onClick={() => setDeleteOpen(true)}
                    disabled={!onDelete || !!wrolModeEnabled || working}
                >
                    Delete...
                </Menu.Item>
            </Menu.Dropdown>
        </Menu>
        <TranscodeModal
            open={transcodeOpen}
            onClose={handleJobModalClose}
            fileGroupId={videoFile?.id}
            video={video}
            audioOnly={isAudio}
            job={jobKind === 'transcode' ? job : null}
            jobId={jobKind === 'transcode' ? jobId : null}
            onQueued={queueJob('transcode')}
            onCancelJob={cancel}
        />
        <TrimModal
            open={!!trimAt}
            onClose={handleJobModalClose}
            fileGroupId={videoFile?.id}
            position={trimAt?.position}
            duration={trimAt?.duration}
            src={trimAt?.src}
            audioOnly={isAudio}
            job={jobKind === 'trim' ? job : null}
            jobId={jobKind === 'trim' ? jobId : null}
            onQueued={queueJob('trim')}
            onCancelJob={cancel}
        />
        <CaptionsModal
            open={captionsOpen}
            onClose={handleJobModalClose}
            fileGroupId={videoFile?.id}
            hasCaptions={hasCaptions}
            job={jobKind === 'captions' ? job : null}
            jobId={jobKind === 'captions' ? jobId : null}
            onQueued={queueJob('captions')}
            onCancelJob={cancel}
        />
        <EditVideoModal
            open={editOpen}
            onClose={() => setEditOpen(false)}
            fileGroupId={videoFile?.id}
            videoFile={videoFile}
            description={description}
            onSaved={onSaved}
        />
        <Confirm
            open={deleteOpen}
            title='Delete video?'
            confirmLabel='Delete'
            destructive
            loading={deleting}
            onConfirm={handleDelete}
            onCancel={() => setDeleteOpen(false)}
        >
            Are you sure you want to delete this video?  All files related to this video will be deleted.
            It will not be downloaded again!
        </Confirm>
    </>
}

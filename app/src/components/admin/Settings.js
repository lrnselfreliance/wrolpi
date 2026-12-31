import React from "react";
import {SettingsContext, StatusContext} from "../../contexts/contexts";
import {checkUpgrade, postRestart, postShutdown, saveSettings as saveSettingsApi, triggerUpgrade} from "../../api";
import {getServices, startService, stopService} from "../../api/controller";
import {
    APIButton,
    ErrorMessage,
    HelpHeader,
    InfoPopup,
    RefreshHeader,
    Toggle,
    useMessageDismissal,
    WROLModeMessage
} from "../Common";
import {useConfigs, useDockerized} from "../../hooks/customHooks";
import {ConfigsTable} from "./Configs";
import {WorkerSection} from "./WorkerSection";
import {navColorHexMap} from "../Vars";
import {Link} from "react-router";
import {
    Autocomplete,
    Button,
    Divider,
    Grid,
    Header,
    Icon,
    Loading,
    Modal,
    Panel,
    Select,
    ThemePicker,
    toast,
    PathInput,
    TextInput,
} from "../ui";

function ThemeSegment() {
    return <Panel>
        <Header as='h2'>Theme</Header>
        <p>Choose how WROLPi looks. The choice is saved in this browser, so each device can
            differ.</p>

        <ThemePicker/>

        <Divider/>

        <Header as='h3'>Preview</Header>
        <p>See every part of the interface in the theme you picked.</p>
        <Link to='/theme-sample'>
            <Button icon='eye'>View the components</Button>
        </Link>
    </Panel>;
}

export function ShutdownButton() {
    const dockerized = useDockerized();

    const handleShutdown = async () => {
        try {
            const response = await postShutdown();
            if (response && response['code'] === 'SHUTDOWN_FAILED') {
                toast({
                    title: 'Shutdown Failed',
                    description: response['error'],
                    time: 5000,
                    type: "error",
                })
            } else if (response && response['code'] === 'NATIVE_ONLY') {
                toast({
                    title: 'Shutdown Failed',
                    description: 'Cannot shutdown while running in Docker',
                    time: 5000,
                    type: "error",
                })
            } else if (response !== null) {
                toast({
                    title: 'Shutdown Failed',
                    description: 'Unknown error when attempting shutdown',
                    time: 5000,
                    type: "error",
                })
            }
        } catch (e) {
            toast({
                title: 'Shutdown Failed',
                description: 'Failed to request WROLPi shutdown',
                time: 5000,
                type: "error",
            })
            throw e;
        }
    }

    return <APIButton
        size='huge'
        role='danger'
        onClick={handleShutdown}
        confirmContent='Are you sure you want to turn off your WROLPi?'
        confirmButton='Shutdown'
        disabled={dockerized}
    >
        Shutdown
    </APIButton>
}

// The branches offered in the upgrade branch picker; any other branch name can be typed.
const UPGRADE_BRANCHES = ['master', 'release'];

export function UpgradeBranchInput({currentBranch, value, onChange, disabled}) {
    const data = [...new Set([currentBranch, ...UPGRADE_BRANCHES].filter(Boolean))];
    return <Autocomplete
        label='Branch'
        description='Choose a branch, or type the name of another.'
        data={data}
        value={value}
        onChange={onChange}
        disabled={disabled}
        // Always list every branch; the typed value is a choice of its own, not a search.
        filter={({options}) => options}
        style={{maxWidth: '20em', marginBottom: '1em'}}
    />;
}

export function UpgradeSegment() {
    const {status, fetchStatus, loaded} = React.useContext(StatusContext);
    const dockerized = useDockerized();
    const [upgrading, setUpgrading] = React.useState(false);
    const [checking, setChecking] = React.useState(false);
    const currentBranch = status?.git_branch;
    // null until the user picks a branch, so the current branch is shown once status arrives.
    const [chosenBranch, setChosenBranch] = React.useState(null);
    const branch = (chosenBranch ?? currentBranch ?? '').trim();
    const switchingBranch = Boolean(branch) && branch !== currentBranch;

    const handleCheckUpgrade = async () => {
        setChecking(true);
        try {
            await checkUpgrade(true);  // Force a fresh check
            toast({
                type: 'info',
                title: 'Update Check Complete',
                description: 'Checked for updates from git remote.',
                time: 3000,
            });
        } finally {
            setChecking(false);
            await fetchStatus();
        }
    };

    const handleUpgrade = async () => {
        setUpgrading(true);
        try {
            const response = await triggerUpgrade(branch || null);
            if (response.ok) {
                // Redirect to Controller UI for upgrade status
                window.location.href = '/controller/?upgrade=true';
            } else {
                setUpgrading(false);
            }
        } catch (e) {
            setUpgrading(false);
        }
    };

    // Not available in Docker
    if (dockerized) {
        return <Panel id='upgrade'>
            <Header as='h3'>System Upgrade</Header>
            <p>Upgrades are not available in Docker environments. Please upgrade your Docker images manually.</p>
        </Panel>;
    }

    // Nothing is known until the first status poll lands; "up to date" is a claim about the server.
    if (!loaded) {
        return <Panel id='upgrade'>
            <Header as='h3'>System Upgrade</Header>
            <Loading/>
        </Panel>;
    }

    const branchInput = <UpgradeBranchInput
        currentBranch={currentBranch}
        value={branch}
        onChange={setChosenBranch}
        disabled={upgrading}
    />;

    const upgradeButton = <APIButton
        role='save'
        size='big'
        onClick={handleUpgrade}
        disabled={upgrading || !branch}
        confirmContent={switchingBranch
            ? `This will switch WROLPi from branch ${currentBranch || 'unknown'} to ${branch}. `
            + 'The system will be temporarily unavailable during the upgrade. Are you sure?'
            : 'This will upgrade WROLPi. The system will be temporarily unavailable during the upgrade. Are you sure?'}
        confirmButton='Start Upgrade'
    >
        {upgrading ? 'Starting Upgrade...' : switchingBranch ? `Upgrade to ${branch}` : 'Upgrade Now'}
    </APIButton>;

    // No update available
    if (!status?.update_available) {
        return <Panel id='upgrade'>
            <Header as='h3'>System Upgrade</Header>
            <p>Your WROLPi is up to date.</p>
            <p>Version: <strong>v{status?.version}</strong> on branch <strong>{currentBranch || 'unknown'}</strong>
            </p>
            {branchInput}
            <APIButton
                role='primary'
                onClick={handleCheckUpgrade}
                disabled={checking}
            >
                {checking ? 'Checking...' : 'Check for Upgrades'}
            </APIButton>
            {/* An up-to-date branch has nothing to upgrade; another branch can still be switched to. */}
            {switchingBranch && upgradeButton}
        </Panel>;
    }

    // Update available
    return <Panel id='upgrade'>
        <Header as='h3' icon='arrow alternate circle up'>
            Upgrade Available
        </Header>
        <p>Branch: <strong>{currentBranch}</strong></p>
        <p>Current commit: <strong>{status?.current_commit}</strong></p>
        <p>Latest commit: <strong>{status?.latest_commit}</strong></p>
        <p><strong>{status?.commits_behind}</strong> commit(s) behind</p>

        {branchInput}
        {upgradeButton}
    </Panel>;
}

export function RestartButton() {
    const dockerized = useDockerized();

    const handleRestart = async () => {
        try {
            const response = await postRestart();
            if (response && response['code'] === 'SHUTDOWN_FAILED') {
                toast({
                    title: 'Restart Failed',
                    description: response['error'],
                    time: 5000,
                    type: "error",
                })
            } else if (response && response['code'] === 'NATIVE_ONLY') {
                toast({
                    title: 'Restart Failed',
                    description: 'Cannot restart while running in Docker',
                    time: 5000,
                    type: "error",
                })
            } else if (response !== null) {
                toast({
                    title: 'Restart Failed',
                    description: 'Unknown error when attempting restart',
                    time: 5000,
                    type: "error",
                })
            }
        } catch (e) {
            toast({
                title: 'Restart Failed',
                description: 'Failed to request WROLPi restart',
                time: 5000,
                type: "error",
            })
            throw e;
        }
    }

    return <APIButton
        size='huge'
        role='retry'
        onClick={handleRestart}
        confirmContent='Are you sure you want to reboot your WROLPi?'
        confirmButton='Restart'
        disabled={dockerized}
    >
        Restart
    </APIButton>
}

const levelNameMap = {
    5: 'Trace',
    4: 'Debug',
    3: 'Info',
    2: 'Warning',
    1: 'Critical'
}

function logLevelToName(logLevel) {
    // Convert app log level to name.
    return levelNameMap[logLevel]
}

function fromApiLogLevel(logLevel) {
    // Python API uses levels on the left.  App uses levels on the right to display <input> direction correctly.
    return {
        40: 1,
        30: 2,
        20: 3,
        10: 4,
        5: 5,
    }[logLevel]
}

function toApiLogLevel(logLevel) {
    // Reverse the above levels.
    return {
        5: 5,
        4: 10,
        3: 20,
        2: 30,
        1: 40,
    }[logLevel]
}

function WROLModeSection() {
    const {settings, fetchSettings} = React.useContext(SettingsContext);
    const wrolMode = settings?.wrol_mode || false;

    const toggleWROLMode = async (checked) => {
        try {
            await saveSettingsApi({wrol_mode: checked});
            await fetchSettings();  // Refresh context immediately
        } catch (e) {
            toast({
                type: 'error',
                title: 'Failed to toggle WROL Mode',
                description: e.message,
                time: 5000,
            });
        }
    };

    return (
        <Panel danger>
            <Header as='h3' icon='shield'>
                WROL Mode
            </Header>
            <p>
                Enable read-only mode. No content can be deleted or modified.
                Enable this when the SHTF and you want to prevent any potential loss of data.
            </p>
            <p style={{fontSize: '0.9em', color: 'var(--muted)'}}>
                Note: User settings and tags can still be modified.
            </p>
            <Toggle
                checked={wrolMode}
                onChange={toggleWROLMode}
                label={wrolMode ? 'WROL Mode Enabled' : 'WROL Mode Disabled'}
            />
        </Panel>
    );
}


export function SettingsPage() {
    const [disabled, setDisabled] = React.useState(false);
    const [editSpecialDirectories, setEditSpecialDirectories] = React.useState(false);
    const [ready, setReady] = React.useState(false);
    const [pendingSave, setPendingSave] = React.useState(false);
    const {clearAll} = useMessageDismissal();
    const dockerized = useDockerized();

    // Trace level modal state
    const [traceModalOpen, setTraceModalOpen] = React.useState(false);
    const [traceCountdown, setTraceCountdown] = React.useState(5);
    const [traceSwitching, setTraceSwitching] = React.useState(false);
    const [isDevMode, setIsDevMode] = React.useState(false);

    // Get current settings from the API.
    const {
        settings, saveSettings, fetchSettings, loaded: settingsLoaded, failed: settingsFailed,
    } = React.useContext(SettingsContext);
    const {status} = React.useContext(StatusContext);
    // Used to track changes to the settings form between saves/loads.
    const [state, setState] = React.useState({});

    const {configs, loading, importConfig, saveConfig, fetchConfigs} = useConfigs();

    React.useEffect(() => {
        fetchConfigs();
    }, []);

    // Check if we're running in dev mode (wrolpi-api-dev service)
    React.useEffect(() => {
        if (!dockerized) {
            const checkDevMode = async () => {
                try {
                    const services = await getServices();
                    const apiDevService = services.find(s => s.name === 'wrolpi-api-dev');
                    setIsDevMode(apiDevService?.status === 'running');
                } catch (e) {
                    console.error('Failed to check dev mode status:', e);
                }
            };
            checkDevMode();
        }
    }, [dockerized]);

    const localFetchSettings = async () => {
        console.debug('fetching settings...');
        try {
            await fetchSettings();
            console.debug('successfully fetched settings');
        } catch (e) {
            console.error('failed to fetch settings!');
            throw e;
        }
    }

    const localSaveSettings = async (newSettings) => {
        // Check if trace level is selected (5 = trace in frontend)
        const isTraceLevel = newSettings.log_level === 5;

        // In native mode, if trace is selected and not already in dev mode, show confirmation modal
        if (isTraceLevel && !dockerized && !isDevMode) {
            setTraceModalOpen(true);
            return;
        }

        // Otherwise, save normally
        await doSaveSettings(newSettings);
    }

    const doSaveSettings = async (newSettings) => {
        setDisabled(true);
        setPendingSave(true);
        newSettings.download_timeout = parseInt(newSettings.download_timeout);
        newSettings.download_wait = parseInt(newSettings.download_wait);
        // Empty daily-limit fields become 0 (unlimited); a number is sent as-is.  Sending 0 rather than
        // null matters because the settings API drops null fields, which would leave a previously-saved
        // limit active when the user clears the field.
        newSettings.download_daily_limit_per_domain = newSettings.download_daily_limit_per_domain === ''
            ? 0 : parseInt(newSettings.download_daily_limit_per_domain);
        newSettings.download_daily_limit_global = newSettings.download_daily_limit_global === ''
            ? 0 : parseInt(newSettings.download_daily_limit_global);
        newSettings.log_level = toApiLogLevel(newSettings.log_level);
        try {
            await saveSettings(newSettings);
            await localFetchSettings();
        } finally {
            setDisabled(false);
            setPendingSave(false);
        }
    }

    const handleTraceModalConfirm = async () => {
        setTraceSwitching(true);
        setTraceCountdown(5);

        // Start countdown
        const countdownInterval = setInterval(() => {
            setTraceCountdown(prev => {
                if (prev <= 1) {
                    clearInterval(countdownInterval);
                    return 0;
                }
                return prev - 1;
            });
        }, 1000);

        // Wait for countdown
        await new Promise(resolve => setTimeout(resolve, 5000));

        try {
            // Save settings first
            await doSaveSettings({...state});

            // Switch to dev mode: stop wrolpi-api, start wrolpi-api-dev
            toast({
                type: 'info',
                title: 'Switching to Debug Mode',
                description: 'Stopping production API and starting debug API...',
                time: 3000,
            });

            await stopService('wrolpi-api');
            await startService('wrolpi-api-dev');

            toast({
                type: 'success',
                title: 'Debug Mode Enabled',
                description: 'API is now running in debug mode with trace logging enabled.',
                time: 5000,
            });

            setIsDevMode(true);
        } catch (e) {
            console.error('Failed to switch to dev mode:', e);
            toast({
                type: 'error',
                title: 'Service Switch Failed',
                description: `Failed to switch API services: ${e.message}. You may need to manually restart services.`,
                time: 10000,
            });
        } finally {
            setTraceSwitching(false);
            setTraceModalOpen(false);
            setTraceCountdown(5);
        }
    }

    const handleTraceModalCancel = () => {
        // Reset log level to previous value and close modal
        setState({...state, log_level: fromApiLogLevel(settings.log_level)});
        setTraceModalOpen(false);
    }

    React.useEffect(() => {
        console.debug('settings changed, replacing state...');
        // true = show the form, false = still loading, undefined = could not fetch.
        setReady(settingsLoaded ? true : settingsFailed ? undefined : false);
        setState({
            // Only these settings can be changed on the SettingsPage.
            archive_destination: settings.archive_destination,
            download_on_startup: settings.download_on_startup,
            require_cookies_unlocked: settings.require_cookies_unlocked,
            require_media_mounted: settings.require_media_mounted,
            download_timeout: settings.download_timeout,
            download_wait: settings.download_wait,
            download_daily_limit_per_domain: settings.download_daily_limit_per_domain ?? '',
            download_daily_limit_global: settings.download_daily_limit_global ?? '',
            download_window_start: settings.download_window_start || '',
            download_window_end: settings.download_window_end || '',
            timezone: settings.timezone || '',
            check_for_upgrades: settings.check_for_upgrades,
            ignore_outdated_zims: settings.ignore_outdated_zims,
            log_level: fromApiLogLevel(settings.log_level),
            map_destination: settings.map_destination,
            nav_color: settings.nav_color,
            media_directory: settings.media_directory,
            tags_directory: settings.tags_directory,
            throttle_on_startup: settings.throttle_on_startup,
            videos_destination: settings.videos_destination,
            zims_destination: settings.zims_destination,
            playlists_destination: settings.playlists_destination,
            repos_destination: settings.repos_destination,
            save_ffprobe_json: settings.save_ffprobe_json,
        });
    }, [JSON.stringify(settings), settingsLoaded, settingsFailed]);

    const handleInputChange = async (name, value) => {
        setState({...state, [name]: value});
    }

    const handleTimeoutChange = async (name, value) => {
        // Restrict timeout to numbers.
        value = value.replace(/[^\d]/, '');
        setState({...state, [name]: value});
    }

    const timezoneOptions = Intl.supportedValuesOf('timeZone').map(tz => (
        {value: tz, label: tz}
    ));

    const navColorOptions = Object.keys(navColorHexMap).map(i => {
        return {value: i, label: i.charAt(0).toUpperCase() + i.slice(1)}
    });

    const mediaDirectoryLabel = `${settings.media_directory}/`;

    let body;
    if (ready === true) {
        // Settings have been fetched, display form.
        body = <>
            <p>Any changes will be written to <i>{settings.media_directory}/config/wrolpi.yaml</i>.</p>

            <form id="settings" onSubmit={e => e.preventDefault()}>
                <Grid>
                    <Grid.Col span={12}>
                        <div style={{margin: '0.5em'}}>
                            <Toggle
                                label='CPU Power-save on Startup'
                                disabled={disabled || state.throttle_on_startup === null}
                                checked={state.throttle_on_startup === true}
                                onChange={checked => handleInputChange('throttle_on_startup', checked)}
                            />
                        </div>

                        <div style={{margin: '0.5em'}}>
                            <Toggle
                                label='Ignore outdated Zims'
                                disabled={disabled || state.ignore_outdated_zims === null}
                                checked={state.ignore_outdated_zims === true}
                                onChange={checked => handleInputChange('ignore_outdated_zims', checked)}
                            />
                        </div>

                        <div style={{margin: '0.5em'}}>
                            <Toggle
                                label='Check for upgrades hourly'
                                disabled={disabled || dockerized || state.check_for_upgrades === null}
                                checked={!dockerized && state.check_for_upgrades === true}
                                onChange={checked => handleInputChange('check_for_upgrades', checked)}
                            />
                        </div>

                        <div style={{margin: '0.5em'}}>
                            <Toggle
                                label='Tags Directory'
                                disabled={disabled || state.tags_directory === null}
                                checked={state.tags_directory === true}
                                onChange={checked => handleInputChange('tags_directory', checked)}
                                info='When enabled, WROLPi creates a "tags" directory with hardlinks to all tagged files, organized by tag name.'
                            />
                        </div>

                        <div style={{margin: '0.5em'}}>
                            <Toggle
                                label='Save FFprobe Cache Files'
                                disabled={disabled || state.save_ffprobe_json === null}
                                checked={state.save_ffprobe_json === true}
                                onChange={checked => handleInputChange('save_ffprobe_json', checked)}
                                info='When enabled, FFprobe results are saved as .ffprobe.json files alongside videos. This speeds up reindexing but uses additional disk space (~5KB per video).'
                            />
                        </div>

                        <br/>

                        <label htmlFor='log_levels_input'>Log Level: {logLevelToName(state.log_level)}</label>
                        <br/>
                        <input type='range'
                               id='log_levels_input'
                               list='log_levels'
                               min='1'
                               max='5'
                               value={state.log_level}
                               onChange={e => setState({...state, log_level: parseInt(e.target.value)})}
                               style={{marginBottom: '1em'}}
                        />
                        <datalist id='log_levels'>
                            <option value='1'>Critical</option>
                            <option value='2'>Warning</option>
                            <option value='3'>Info</option>
                            <option value='4'>Debug</option>
                            <option value='5'>Trace</option>
                        </datalist>

                        <br/>

                        <div style={{display: 'flex', alignItems: 'center', gap: 0}}>
                            <Button color={state.nav_color} onClick={e => e.preventDefault()}>Navbar Color</Button>
                            <Select
                                id='settings_navbar_color_dropdown'
                                data={navColorOptions}
                                value={state.nav_color || ''}
                                onChange={value => setState({...state, nav_color: value})}
                                allowDeselect={false}
                                style={{width: '10em'}}
                            />
                        </div>

                    </Grid.Col>
                </Grid>


                <Divider/>

                <Header as='h3'>Download settings</Header>

                <div style={{margin: '0.5em'}}>
                    <Toggle
                        label='Download on Startup'
                        disabled={disabled || state.download_on_startup === null}
                        checked={state.download_on_startup === true}
                        onChange={checked => handleInputChange('download_on_startup', checked)}
                    />
                </div>

                <div style={{margin: '0.5em'}}>
                    <Toggle
                        label={<>
                            Do not download while cookies are locked
                            <InfoPopup
                                content='When enabled, downloads will wait until cookies are unlocked. If no cookies are configured, downloads proceed normally.'/>
                        </>}
                        disabled={disabled || state.require_cookies_unlocked === null}
                        checked={state.require_cookies_unlocked === true}
                        onChange={checked => handleInputChange('require_cookies_unlocked', checked)}
                    />
                </div>

                <div style={{margin: '0.5em'}}>
                    <Toggle
                        label={<>
                            Pause downloads when no drive is mounted
                            <InfoPopup
                                content='When enabled, downloads will not start unless every storage destination (videos, archive, zims, map) is backed by a mounted drive. Prevents filling the SD card on a Raspberry Pi.'/>
                        </>}
                        disabled={disabled || state.require_media_mounted === null}
                        checked={state.require_media_mounted === true}
                        onChange={checked => handleInputChange('require_media_mounted', checked)}
                    />
                </div>

                <div style={{margin: '0.5em 0'}}>
                    <label>
                        <b>Wait Between Downloads</b>
                        <InfoPopup
                            content='Number of seconds to wait after each download completes. This helps download "nicely" by being polite to servers. Set to 0 to disable waiting.'/>
                    </label>
                    <br/>
                    <TextInput
                        value={state.download_wait}
                        disabled={disabled || state.download_wait === null}
                        onChange={e => handleTimeoutChange('download_wait', e.currentTarget.value)}
                    />
                </div>
                <div style={{margin: '0.5em 0'}}>
                    <label>
                        <b>Download Timeout</b>
                        <InfoPopup content='Downloads will be stopped after this many seconds have elapsed.
                            Downloads will never timeout if this is empty.'/>
                    </label>
                    <br/>
                    <TextInput
                        value={state.download_timeout}
                        disabled={disabled || state.download_timeout === null}
                        onChange={e => handleTimeoutChange('download_timeout', e.currentTarget.value)}
                    />
                </div>

                <div style={{margin: '0.5em 0'}}>
                    <label>
                        <b>Daily Download Limit (per domain)</b>
                        <InfoPopup
                            content='Maximum number of downloads from any single domain per day. Recurring
                                Channel/RSS catalog updates do not count; only the videos/archives they create
                                and one-off downloads count. Leave empty or set to 0 for no limit.'/>
                    </label>
                    <br/>
                    <TextInput
                        value={state.download_daily_limit_per_domain}
                        disabled={disabled}
                        onChange={e => handleTimeoutChange('download_daily_limit_per_domain', e.currentTarget.value)}
                    />
                </div>
                <div style={{margin: '0.5em 0'}}>
                    <label>
                        <b>Daily Download Limit (total)</b>
                        <InfoPopup
                            content='Maximum number of downloads across all domains per day. Recurring
                                Channel/RSS catalog updates do not count. Leave empty or set to 0 for no limit.'/>
                    </label>
                    <br/>
                    <TextInput
                        value={state.download_daily_limit_global}
                        disabled={disabled}
                        onChange={e => handleTimeoutChange('download_daily_limit_global', e.currentTarget.value)}
                    />
                </div>

                <div style={{margin: '0.5em 0'}}>
                    <label>
                        <b>Download Window Start</b>
                        <InfoPopup
                            content='Start time for allowed download window (HH:MM, 24-hour). Leave both empty for no restriction.'/>
                    </label>
                    <br/>
                    <TextInput
                        type='time'
                        value={state.download_window_start}
                        disabled={disabled}
                        onChange={e => handleInputChange('download_window_start', e.currentTarget.value)}
                    />
                </div>

                <div style={{margin: '0.5em 0'}}>
                    <label>
                        <b>Download Window End</b>
                        <InfoPopup
                            content='End time for allowed download window (HH:MM, 24-hour). Leave both empty for no restriction.'/>
                    </label>
                    <br/>
                    <TextInput
                        type='time'
                        value={state.download_window_end}
                        disabled={disabled}
                        onChange={e => handleInputChange('download_window_end', e.currentTarget.value)}
                    />
                </div>

                <div style={{margin: '0.5em 0', maxWidth: '20em'}}>
                    <label><b>Timezone</b>
                        <InfoPopup
                            content='IANA timezone (e.g. America/Denver). Leave empty to use system timezone.'/>
                    </label>
                    <Select
                        placeholder='System default'
                        data={timezoneOptions}
                        value={state.timezone || ''}
                        disabled={disabled}
                        searchable
                        clearable
                        onChange={value => setState({...state, timezone: value || ''})}
                    />
                </div>
                {status && status.local_time &&
                    <p>Current local time: <b>{status.local_time.slice(0, 16).replace('T', ' ')}</b></p>}

                <Divider/>

                <Header as='h3'>Special Directories</Header>
                <p>WROLPi will save files to these directories (any video files will be saved to
                    the <i>videos</i> by default, etc.).</p>

                <Grid>
                    <Grid.Col span={{base: 12, sm: 6}}>
                        <PathInput
                            label={<>
                                Archive Directory
                                <InfoPopup
                                    w={340}
                                    content={<>
                                        <p>Variables:</p>
                                        <ul>
                                            <li><code>%(domain)s</code> - Domain name (e.g., "example.com")</li>
                                            <li><code>%(domain_tag)s</code> - Tag name for the domain (empty if no
                                                tag)
                                            </li>
                                            <li><code>%(tag)s</code> - Alias for the tag name</li>
                                            <li><code>%(name)s</code> - Alias for the domain name</li>
                                        </ul>
                                    </>}
                                    position='top'
                                />
                            </>}
                            prefix={mediaDirectoryLabel}
                            value={state.archive_destination}
                            disabled={!editSpecialDirectories}
                            onChange={e => handleInputChange('archive_destination', e.currentTarget.value)}
                        />
                    </Grid.Col>
                    <Grid.Col span={{base: 12, sm: 6}}>
                        <PathInput
                            label={<>
                                Videos Directory
                                <InfoPopup
                                    w={340}
                                    content={<>
                                        <p>Variables:</p>
                                        <ul>
                                            <li><code>%(channel_name)s</code> - Channel name</li>
                                            <li><code>%(channel_tag)s</code> - Tag name for the channel (empty if no
                                                tag)
                                            </li>
                                            <li><code>%(channel_domain)s</code> - Domain from the channel URL</li>
                                            <li><code>%(tag)s</code> - Alias for the tag name</li>
                                            <li><code>%(name)s</code> - Alias for the channel name</li>
                                        </ul>
                                    </>}
                                    position='top'
                                />
                            </>}
                            prefix={mediaDirectoryLabel}
                            value={state.videos_destination}
                            disabled={!editSpecialDirectories}
                            onChange={e => handleInputChange('videos_destination', e.currentTarget.value)}
                        />
                    </Grid.Col>
                    <Grid.Col span={{base: 12, sm: 6}}>
                        <PathInput
                            label='Map Directory'
                            prefix={mediaDirectoryLabel}
                            value={state.map_destination}
                            disabled={!editSpecialDirectories}
                            onChange={e => handleInputChange('map_destination', e.currentTarget.value)}
                        />
                    </Grid.Col>
                    <Grid.Col span={{base: 12, sm: 6}}>
                        <PathInput
                            label='Zims Directory'
                            prefix={mediaDirectoryLabel}
                            value={state.zims_destination}
                            disabled={!editSpecialDirectories}
                            onChange={e => handleInputChange('zims_destination', e.currentTarget.value)}
                        />
                    </Grid.Col>
                    <Grid.Col span={{base: 12, sm: 6}}>
                        <PathInput
                            label='Playlists Directory'
                            prefix={mediaDirectoryLabel}
                            value={state.playlists_destination}
                            disabled={!editSpecialDirectories}
                            onChange={e => handleInputChange('playlists_destination', e.currentTarget.value)}
                        />
                    </Grid.Col>
                    <Grid.Col span={{base: 12, sm: 6}}>
                        <PathInput
                            label={<>
                                Repos Directory
                                <InfoPopup
                                    content={<>
                                        <p>Variables:</p>
                                        <ul>
                                            <li><code>%(repo_name)s</code> - Repo name</li>
                                            <li><code>%(repo_tag)s</code> - Tag name for the repo (empty if no tag)
                                            </li>
                                            <li><code>%(repo_owner)s</code> - Owner from the repo URL</li>
                                            <li><code>%(repo_host)s</code> - Host from the repo URL</li>
                                        </ul>
                                        <p>Must start with a fixed directory (like <code>repos/</code>), which
                                            is never indexed, and contain <code>%(repo_name)s</code>.</p>
                                    </>}
                                    position='top'
                                />
                            </>}
                            prefix={mediaDirectoryLabel}
                            value={state.repos_destination}
                            disabled={!editSpecialDirectories}
                            onChange={e => handleInputChange('repos_destination', e.currentTarget.value)}
                        />
                    </Grid.Col>
                    <Grid.Col span={12}>
                        <Toggle
                            label='Edit Directories'
                            disabled={disabled}
                            checked={editSpecialDirectories === true}
                            onChange={checked => setEditSpecialDirectories(checked)}
                        />
                    </Grid.Col>
                </Grid>

                <Divider/>

                <APIButton
                    id='settings_save_button'
                    role='save'
                    size='big'
                    onClick={() => localSaveSettings(state)}
                    obeyWROLMode={true}
                    disabled={disabled}
                >Save</APIButton>

                {pendingSave && <Loading>Saving settings...</Loading>}

            </form>
        </>
    } else if (ready === false) {
        body = <Loading/>
    } else {
        body = <ErrorMessage>Unable to fetch settings</ErrorMessage>
    }

    const configsSegment = <Panel>
        <RefreshHeader
            header='Configs'
            popupContents='Check if configs are valid'
            onRefresh={fetchConfigs}
        />

        <p>These configs control this WROLPi; they are the source of truth. Any changes to configs will be applied to
            the database when imported (typically at startup).</p>

        <ConfigsTable
            configs={configs}
            loading={loading}
            importConfig={importConfig}
            saveConfig={saveConfig}
            fetchConfigs={fetchConfigs}
        />

        <Divider/>

        <HelpHeader
            headerSize={'h3'}
            headerContent='Root CA Certificate'
            helpPath='/system/certificates/'
        />
        <p>Install the WROLPi Root CA certificate on your devices to trust all HTTPS connections to this WROLPi.
            You only need to do this once per device.</p>
        <a href='/ca.crt' download='wrolpi-ca.crt'>
            <Button role='primary' icon='download'>Download Root CA Certificate</Button>
        </a>
    </Panel>;

    // `wrolpi-stack`: these panels sit in a wrapper of this page's own, so the stack on
    // PageContainer does not reach them and this wrapper is what has to space them.
    return <div className='wrolpi-stack'>
        <WROLModeMessage content='Settings are disabled because WROL Mode is enabled.'/>

        <Panel>
            <Header as='h2'>Settings</Header>
            {body}
        </Panel>

        <ThemeSegment/>

        {configsSegment}

        <WorkerSection/>

        <UpgradeSegment/>

        <WROLModeSection/>

        <Panel>
            <Header as='h1'>Browser Settings</Header>
            <APIButton onClick={clearAll}>Show All Hints</APIButton>
        </Panel>

        {/* Trace Level Modal - shown when user selects trace level in native mode */}
        <Modal
            open={traceModalOpen}
            onClose={() => !traceSwitching && handleTraceModalCancel()}
            size='small'
        >
            <Modal.Header>
                <Icon name='bug'/> Enable Debug Mode for Trace Logging
            </Modal.Header>
            <Modal.Content>
                {traceSwitching ? (
                    <>
                        <p>
                            <Icon name='spinner' loading/>
                            {traceCountdown > 0
                                ? `Switching to debug mode in ${traceCountdown} seconds...`
                                : 'Switching API services...'}
                        </p>
                        <p style={{color: 'var(--muted)', fontSize: '0.9em'}}>
                            The API will restart. This page may temporarily lose connection.
                        </p>
                    </>
                ) : (
                    <>
                        <p>
                            Trace logging requires running the API in debug mode, which has slightly reduced
                            performance (2 workers instead of 5).
                        </p>
                        <p>
                            This will save your settings and restart the API service. The page may temporarily
                            lose connection during the switch.
                        </p>
                        <p style={{color: 'var(--muted)', fontSize: '0.9em'}}>
                            You can switch back to production mode later from the Controller page.
                        </p>
                    </>
                )}
            </Modal.Content>
            <Modal.Actions>
                <Button
                    role='cancel'
                    onClick={handleTraceModalCancel}
                    disabled={traceSwitching}
                >
                    Cancel
                </Button>
                <Button
                    role='save'
                    onClick={handleTraceModalConfirm}
                    disabled={traceSwitching}
                    icon='check'
                >
                    Enable Debug Mode
                </Button>
            </Modal.Actions>
        </Modal>
    </div>;
}

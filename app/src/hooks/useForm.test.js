import React from 'react';
import {act, fireEvent, renderHook, screen, waitFor} from '@testing-library/react';
import {
    commaSeparatedValidator,
    InputForm,
    NumberInputForm,
    ToggleForm,
    UrlInput,
    UrlsTextarea,
    useForm
} from './useForm';
import {renderWithProviders} from '../test-utils';

// Mock lodash debounce to control timing in tests
jest.mock('lodash', () => {
    const actual = jest.requireActual('lodash');
    return {
        ...actual,
        debounce: (fn) => {
            const debounced = (...args) => fn(...args);
            debounced.cancel = jest.fn();
            return debounced;
        },
    };
});

describe('useForm', () => {
    let consoleErrorSpy;
    let consoleDebugSpy;

    beforeEach(() => {
        consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation(() => {
        });
        consoleDebugSpy = jest.spyOn(console, 'debug').mockImplementation(() => {
        });
    });

    afterEach(() => {
        consoleErrorSpy.mockRestore();
        consoleDebugSpy.mockRestore();
    });

    describe('initialization', () => {
        it('initializes with defaultFormData', () => {
            const defaultData = {name: 'test', value: 123};
            const {result} = renderHook(() => useForm({
                defaultFormData: defaultData,
                submitter: jest.fn(),
            }));

            expect(result.current.formData).toEqual(defaultData);
        });

        it('starts with correct initial states', () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {},
                submitter: jest.fn(),
            }));

            expect(result.current.dirty).toBe(false);
            expect(result.current.loading).toBe(false);
            expect(result.current.disabled).toBe(false);
            expect(result.current.error).toBe(null);
            // Ready starts true when there are no validators or required fields
            expect(result.current.ready).toBe(true);
        });

        it('calls fetcher on mount if provided', async () => {
            const fetcher = jest.fn().mockResolvedValue({fetched: 'data'});

            renderHook(() => useForm({
                fetcher,
                defaultFormData: {},
                submitter: jest.fn(),
            }));

            await waitFor(() => {
                expect(fetcher).toHaveBeenCalledTimes(1);
            });
        });

        it('updates formData when fetcher resolves', async () => {
            const fetchedData = {name: 'fetched', value: 456};
            const fetcher = jest.fn().mockResolvedValue(fetchedData);

            const {result} = renderHook(() => useForm({
                fetcher,
                defaultFormData: {name: 'default'},
                submitter: jest.fn(),
            }));

            await waitFor(() => {
                expect(result.current.formData).toEqual(fetchedData);
            });
            expect(result.current.error).toBe(null);
        });

        it('sets form error and stays not ready when fetcher rejects', async () => {
            const fetcher = jest.fn().mockRejectedValue(new Error('Domain not found'));

            const {result} = renderHook(() => useForm({
                fetcher,
                defaultFormData: {},
                submitter: jest.fn(),
            }));

            await waitFor(() => {
                expect(result.current.error).toBe('Domain not found');
            });
            expect(result.current.ready).toBe(false);
            expect(consoleErrorSpy).toHaveBeenCalledWith(
                'Failed to fetch form data:',
                expect.any(Error),
            );
        });

        it('clears form error when a subsequent fetch succeeds', async () => {
            const fetcher = jest.fn()
                .mockRejectedValueOnce(new Error('Domain not found'))
                .mockResolvedValueOnce({name: 'recovered'});

            const {result} = renderHook(() => useForm({
                fetcher,
                defaultFormData: {},
                submitter: jest.fn(),
            }));

            await waitFor(() => {
                expect(result.current.error).toBe('Domain not found');
            });

            await act(async () => {
                await result.current.fetcher();
            });

            await waitFor(() => {
                expect(result.current.error).toBe(null);
                expect(result.current.formData).toEqual({name: 'recovered'});
            });
            expect(result.current.ready).toBe(true);
        });

        it('initializes with empty object when no defaultFormData provided', () => {
            const {result} = renderHook(() => useForm({
                submitter: jest.fn(),
            }));

            expect(result.current.formData).toEqual({});
        });
    });

    describe('submit lifecycle', () => {
        it('refuses to submit when not ready', async () => {
            const submitter = jest.fn();
            const {result} = renderHook(() => useForm({
                defaultFormData: {},
                submitter,
            }));

            // Force ready to false by adding a required field that's empty.  A field registers
            // after the call which registered it returns, which an async act waits for.
            await act(async () => {
                result.current.getInputProps({name: 'required_field', required: true});
            });

            await act(async () => {
                await result.current.onSubmit();
            });

            expect(submitter).not.toHaveBeenCalled();
            expect(consoleErrorSpy).toHaveBeenCalledWith('Refusing to submit form because it is not ready');
        });

        it('sets loading and disabled during submission', async () => {
            let resolveSubmit;
            const submitter = jest.fn(() => new Promise(resolve => {
                resolveSubmit = resolve;
            }));

            const {result} = renderHook(() => useForm({
                defaultFormData: {name: 'test'},
                submitter,
            }));

            // Start submission
            let submitPromise;
            act(() => {
                submitPromise = result.current.onSubmit();
            });

            // During submission - loading and disabled are set synchronously
            expect(result.current.loading).toBe(true);
            expect(result.current.disabled).toBe(true);
            // Note: ready is set to false in onSubmit, but the useEffect that computes
            // ready may run after this check. The key assertion is loading/disabled.

            // Complete submission
            await act(async () => {
                resolveSubmit();
                await submitPromise;
            });

            // After submission - states are reset
            expect(result.current.loading).toBe(false);
            expect(result.current.disabled).toBe(false);
        });

        it('calls submitter with form data', async () => {
            const formData = {name: 'test', value: 123};
            const submitter = jest.fn().mockResolvedValue(undefined);

            const {result} = renderHook(() => useForm({
                defaultFormData: formData,
                submitter,
            }));

            await act(async () => {
                await result.current.onSubmit();
            });

            expect(submitter).toHaveBeenCalledWith(formData);
        });

        it('calls onSuccess after successful submit', async () => {
            const onSuccess = jest.fn();
            const submitter = jest.fn().mockResolvedValue(undefined);

            const {result} = renderHook(() => useForm({
                defaultFormData: {name: 'test'},
                submitter,
                onSuccess,
            }));

            await act(async () => {
                await result.current.onSubmit();
            });

            expect(onSuccess).toHaveBeenCalled();
        });

        it('does not call onFailure on successful submit', async () => {
            const onSuccess = jest.fn();
            const onFailure = jest.fn();
            const submitter = jest.fn().mockResolvedValue(undefined);

            const {result} = renderHook(() => useForm({
                defaultFormData: {name: 'test'},
                submitter,
                onSuccess,
                onFailure,
            }));

            await act(async () => {
                await result.current.onSubmit();
            });

            expect(onSuccess).toHaveBeenCalled();
            expect(onFailure).not.toHaveBeenCalled();
        });

        it('clears form when clearOnSuccess is true', async () => {
            const emptyFormData = {name: '', value: 0};
            const submitter = jest.fn().mockResolvedValue(undefined);

            const {result} = renderHook(() => useForm({
                defaultFormData: {name: 'test', value: 123},
                emptyFormData,
                submitter,
                clearOnSuccess: true,
            }));

            await act(async () => {
                await result.current.onSubmit();
            });

            expect(result.current.formData).toEqual(emptyFormData);
        });

        it('clears only the named paths when clearPathsOnSuccess is given', async () => {
            const submitter = jest.fn().mockResolvedValue(undefined);

            const {result} = renderHook(() => useForm({
                defaultFormData: {urls: '', tag_names: [], settings: {audio_only: false}},
                emptyFormData: {urls: '', tag_names: [], settings: {audio_only: false}},
                submitter,
                clearPathsOnSuccess: ['url', 'urls'],
            }));

            await act(async () => {
                result.current.setValue('urls', 'https://example.com/one');
                result.current.setValue('tag_names', ['Radio']);
                result.current.setValue('settings.audio_only', true);
            });
            await act(async () => {
                await result.current.onSubmit();
            });

            // What identified the submission is gone; what configured it is not.
            expect(result.current.formData.urls).toEqual('');
            expect(result.current.formData.tag_names).toEqual(['Radio']);
            expect(result.current.formData.settings.audio_only).toBe(true);
        });

        /*
         * The forms name both spellings because a single-URL form has `url` and a textarea form
         * has `urls`.  Creating the absent one leaves a field the form never declared, which
         * keeps it `dirty` against its own defaults forever.
         */
        it('does not invent a path the form does not have', async () => {
            const submitter = jest.fn().mockResolvedValue(undefined);

            const {result} = renderHook(() => useForm({
                defaultFormData: {urls: ''},
                emptyFormData: {urls: ''},
                submitter,
                clearPathsOnSuccess: ['url', 'urls'],
            }));

            await act(async () => {
                await result.current.onSubmit();
            });

            expect('url' in result.current.formData).toBe(false);
            expect(result.current.formData.urls).toEqual('');
        });

        it('re-fetches when fetchOnSuccess is true', async () => {
            const fetchedData = {name: 'refetched'};
            const fetcher = jest.fn().mockResolvedValue(fetchedData);
            const submitter = jest.fn().mockResolvedValue(undefined);

            const {result} = renderHook(() => useForm({
                fetcher,
                defaultFormData: {name: 'initial'},
                submitter,
                fetchOnSuccess: true,
            }));

            // Wait for initial fetch
            await waitFor(() => {
                expect(fetcher).toHaveBeenCalledTimes(1);
            });

            await act(async () => {
                await result.current.onSubmit();
            });

            // Should have been called twice (init + after submit)
            expect(fetcher).toHaveBeenCalledTimes(2);
        });

        it('handles submitter errors gracefully', async () => {
            const submitter = jest.fn().mockRejectedValue(new Error('Submit failed'));
            const onFailure = jest.fn();

            const {result} = renderHook(() => useForm({
                defaultFormData: {name: 'test'},
                submitter,
                onFailure,
            }));

            await act(async () => {
                try {
                    await result.current.onSubmit();
                } catch (e) {
                    // Expected to throw
                }
            });

            // Should still reset loading/disabled states
            expect(result.current.loading).toBe(false);
            expect(result.current.disabled).toBe(false);
            expect(onFailure).toHaveBeenCalled();
        });
    });

    describe('form data management', () => {
        it('setValue updates value at path', () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {name: 'original'},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.setValue('name', 'updated');
            });

            expect(result.current.formData.name).toBe('updated');
        });

        it('setValue handles nested paths', () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {config: {nested: {value: 'original'}}},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.setValue('config.nested.value', 'updated');
            });

            expect(result.current.formData.config.nested.value).toBe('updated');
        });

        it('handleInputEvent extracts value from event', () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {username: ''},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.handleInputEvent({
                    preventDefault: jest.fn(),
                    target: {
                        type: 'text',
                        value: 'newvalue',
                        name: 'username',
                        dataset: {},
                    },
                });
            });

            expect(result.current.formData.username).toBe('newvalue');
        });

        it('handleInputEvent converts number inputs to integers', () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {count: 0},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.handleInputEvent({
                    preventDefault: jest.fn(),
                    target: {
                        type: 'number',
                        value: '42',
                        name: 'count',
                        dataset: {},
                    },
                });
            });

            expect(result.current.formData.count).toBe(42);
            expect(typeof result.current.formData.count).toBe('number');
        });

        it('handleInputEvent preserves decimals for float-friendly number inputs (e.g. sleep_requests)', () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {sleep_requests: ''},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.handleInputEvent({
                    preventDefault: jest.fn(),
                    target: {
                        type: 'number',
                        value: '0.75',
                        name: 'sleep_requests',
                        dataset: {},
                    },
                });
            });

            expect(typeof result.current.formData.sleep_requests).toBe('number');
            expect(result.current.formData.sleep_requests).toBe(0.75);
        });

        it('handleInputEvent accepts a value-shaped event with no preventDefault (Mantine NumberInput)', () => {
            // Mantine's NumberInput hands back the value, so NumberField wraps it in a bare
            // {target} object.  Typing must not throw "e.preventDefault is not a function".
            const {result} = renderHook(() => useForm({
                defaultFormData: {settings: {sleep_requests: ''}},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.handleInputEvent({
                    target: {type: 'number', value: 0.75, dataset: {path: 'settings.sleep_requests'}},
                });
            });

            expect(result.current.formData.settings.sleep_requests).toBe(0.75);
        });

        it('getInputProps onChange accepts a value-shaped event with no preventDefault', async () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {settings: {depth: ''}},
                submitter: jest.fn(),
            }));

            await act(async () => {
                const [inputProps] = result.current.getInputProps({name: 'depth', path: 'settings.depth', type: 'number'});
                await inputProps.onChange({
                    target: {type: 'number', value: 3, dataset: {path: 'settings.depth'}},
                });
            });

            expect(result.current.formData.settings.depth).toBe(3);
        });

        it('handleInputEvent uses data-path attribute when available', () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {nested: {field: ''}},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.handleInputEvent({
                    preventDefault: jest.fn(),
                    target: {
                        type: 'text',
                        value: 'pathvalue',
                        name: 'ignored',
                        dataset: {path: 'nested.field'},
                    },
                });
            });

            expect(result.current.formData.nested.field).toBe('pathvalue');
        });

        it('reset restores to emptyFormData when provided', () => {
            const emptyFormData = {name: '', value: null};
            const {result} = renderHook(() => useForm({
                defaultFormData: {name: 'test', value: 123},
                emptyFormData,
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.setValue('name', 'modified');
            });

            act(() => {
                result.current.reset();
            });

            expect(result.current.formData).toEqual(emptyFormData);
        });

        it('reset restores to defaultFormData when emptyFormData not provided', () => {
            const defaultFormData = {name: 'default', value: 100};
            const {result} = renderHook(() => useForm({
                defaultFormData,
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.setValue('name', 'modified');
            });

            act(() => {
                result.current.reset();
            });

            expect(result.current.formData).toEqual(defaultFormData);
        });
    });

    describe('dirty tracking', () => {
        it('becomes dirty when formData differs from defaultFormData', async () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {name: 'original'},
                submitter: jest.fn(),
            }));

            expect(result.current.dirty).toBe(false);

            act(() => {
                result.current.setValue('name', 'changed');
            });

            await waitFor(() => {
                expect(result.current.dirty).toBe(true);
            });
        });

        it('calls onDirty callback when dirty becomes true', async () => {
            const onDirty = jest.fn();
            const {result} = renderHook(() => useForm({
                defaultFormData: {name: 'original'},
                submitter: jest.fn(),
                onDirty,
            }));

            act(() => {
                result.current.setValue('name', 'changed');
            });

            await waitFor(() => {
                expect(onDirty).toHaveBeenCalled();
            });
        });

        it('uses deep equality for nested objects', async () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {config: {nested: 'value'}},
                submitter: jest.fn(),
            }));

            expect(result.current.dirty).toBe(false);

            act(() => {
                result.current.setValue('config.nested', 'different');
            });

            await waitFor(() => {
                expect(result.current.dirty).toBe(true);
            });
        });
    });

    describe('validation', () => {
        it('validates field and sets error when invalid', async () => {
            const validator = (value) => value.length < 3 ? 'Too short' : null;
            const {result} = renderHook(() => useForm({
                defaultFormData: {name: ''},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.getInputProps({name: 'name', validator});
            });

            act(() => {
                result.current.handleInputEvent({
                    preventDefault: jest.fn(),
                    target: {
                        type: 'text',
                        value: 'ab',
                        name: 'name',
                        dataset: {},
                    },
                });
            });

            await waitFor(() => {
                expect(result.current.ready).toBe(false);
            });
        });

        it('clears error when value becomes valid', async () => {
            const validator = (value) => value.length < 3 ? 'Too short' : null;
            const {result} = renderHook(() => useForm({
                defaultFormData: {name: ''},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.getInputProps({name: 'name', validator});
            });

            // Set invalid value
            act(() => {
                result.current.handleInputEvent({
                    preventDefault: jest.fn(),
                    target: {type: 'text', value: 'ab', name: 'name', dataset: {}},
                });
            });

            // Set valid value
            act(() => {
                result.current.handleInputEvent({
                    preventDefault: jest.fn(),
                    target: {type: 'text', value: 'valid', name: 'name', dataset: {}},
                });
            });

            await waitFor(() => {
                expect(result.current.ready).toBe(true);
            });
        });

        it('handles validator that throws exception', () => {
            const validator = () => {
                throw new Error('Validator crashed');
            };
            const {result} = renderHook(() => useForm({
                defaultFormData: {name: ''},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.getInputProps({name: 'name', validator});
            });

            // Should not throw, just log error
            act(() => {
                result.current.handleInputEvent({
                    preventDefault: jest.fn(),
                    target: {type: 'text', value: 'test', name: 'name', dataset: {}},
                });
            });

            expect(consoleErrorSpy).toHaveBeenCalledWith('Failed to validate name');
        });
    });

    describe('required fields', () => {
        it('form is not ready when required field is empty', async () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {name: ''},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.getInputProps({name: 'name', required: true});
            });

            await waitFor(() => {
                expect(result.current.ready).toBe(false);
            });
        });

        it('form becomes ready when required field has value', async () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {name: 'has value'},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.getInputProps({name: 'name', required: true});
            });

            await waitFor(() => {
                expect(result.current.ready).toBe(true);
            });
        });

        it('zero satisfies a required field', async () => {
            // A download frequency of 0 means "Once".
            const {result} = renderHook(() => useForm({
                defaultFormData: {frequency: null},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.getCustomProps({name: 'frequency', required: true});
            });
            await waitFor(() => {
                expect(result.current.ready).toBe(false);
            });

            act(() => {
                result.current.setValue('frequency', 0);
            });
            await waitFor(() => {
                expect(result.current.formData.frequency).toBe(0);
                expect(result.current.ready).toBe(true);
            });
        });

        it('addRequires marks field as required', async () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {field: ''},
                submitter: jest.fn(),
            }));

            expect(result.current.ready).toBe(true);

            act(() => {
                result.current.getCustomProps({name: 'field', required: true});
            });

            await waitFor(() => {
                expect(result.current.ready).toBe(false);
            });
        });
    });

    describe('props generators', () => {
        describe('getInputProps', () => {
            it('returns props suitable for input elements', () => {
                const {result} = renderHook(() => useForm({
                    defaultFormData: {email: 'test@example.com'},
                    submitter: jest.fn(),
                }));

                const [inputProps] = result.current.getInputProps({name: 'email'});

                expect(inputProps).toHaveProperty('type', 'text');
                expect(inputProps).toHaveProperty('disabled', false);
                expect(inputProps).toHaveProperty('value', 'test@example.com');
                expect(inputProps).toHaveProperty('name', 'email');
                expect(inputProps).toHaveProperty('onChange');
            });

            it('includes error when validation fails', async () => {
                const validator = () => 'Error message';
                const {result} = renderHook(() => useForm({
                    defaultFormData: {field: 'value'},
                    submitter: jest.fn(),
                }));

                act(() => {
                    result.current.getInputProps({name: 'field', validator});
                });

                // Trigger validation
                act(() => {
                    result.current.handleInputEvent({
                        preventDefault: jest.fn(),
                        target: {type: 'text', value: 'x', name: 'field', dataset: {}},
                    });
                });

                const [inputProps] = result.current.getInputProps({name: 'field', validator});

                await waitFor(() => {
                    expect(inputProps.error).toBe('Error message');
                });
            });

            it('applies URL validator for url type', () => {
                const {result} = renderHook(() => useForm({
                    defaultFormData: {url: ''},
                    submitter: jest.fn(),
                }));

                const [inputProps, inputAttrs] = result.current.getInputProps({name: 'url', type: 'url'});

                expect(inputProps.type).toBe('url');
            });
        });

        describe('getCustomProps', () => {
            it('returns props for custom components', () => {
                const {result} = renderHook(() => useForm({
                    defaultFormData: {tags: ['tag1', 'tag2']},
                    submitter: jest.fn(),
                }));

                const [customProps, attrs] = result.current.getCustomProps({
                    name: 'tags',
                    type: 'array',
                });

                expect(customProps).toHaveProperty('disabled', false);
                expect(customProps).toHaveProperty('value', ['tag1', 'tag2']);
                expect(customProps).toHaveProperty('onChange');
                expect(customProps).toHaveProperty('data-path', 'tags');
            });

            it('initializes undefined array fields to empty array', async () => {
                const {result} = renderHook(() => useForm({
                    defaultFormData: {},
                    submitter: jest.fn(),
                }));

                // The default is applied after the call returns, which an async act waits for.
                await act(async () => {
                    result.current.getCustomProps({name: 'newArray', type: 'array'});
                });

                expect(result.current.formData.newArray).toEqual([]);
            });
        });

        describe('getSelectionProps', () => {
            it('returns props for dropdown elements', () => {
                const {result} = renderHook(() => useForm({
                    defaultFormData: {selected: 'option1'},
                    submitter: jest.fn(),
                }));

                const [selectionProps] = result.current.getSelectionProps({name: 'selected'});

                expect(selectionProps).toHaveProperty('disabled', false);
                expect(selectionProps).toHaveProperty('value', 'option1');
                expect(selectionProps).toHaveProperty('onChange');
            });

            it('onChange handler extracts value from event correctly', () => {
                const {result} = renderHook(() => useForm({
                    defaultFormData: {selected: 'option1'},
                    submitter: jest.fn(),
                }));

                const [selectionProps] = result.current.getSelectionProps({name: 'selected'});

                act(() => {
                    // A dropdown passes (event, {value})
                    selectionProps.onChange({}, {value: 'option2'});
                });

                expect(result.current.formData.selected).toBe('option2');
            });
        });
    });

    describe('edge cases and error handling', () => {
        it('logs error when both clearOnSuccess and fetchOnSuccess are true', () => {
            renderHook(() => useForm({
                fetcher: jest.fn(),
                defaultFormData: {},
                submitter: jest.fn(),
                clearOnSuccess: true,
                fetchOnSuccess: true,
            }));

            expect(consoleErrorSpy).toHaveBeenCalledWith('Cannot use both clearOnSuccess and fetchOnSuccess!');
        });

        it('logs error when fetchOnSuccess is true without fetcher', () => {
            renderHook(() => useForm({
                defaultFormData: {},
                submitter: jest.fn(),
                fetchOnSuccess: true,
            }));

            expect(consoleErrorSpy).toHaveBeenCalledWith('Cannot fetchOnSuccess without fetcher!');
        });

        it('handles empty defaultFormData', () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {},
                submitter: jest.fn(),
            }));

            expect(result.current.formData).toEqual({});
            expect(result.current.dirty).toBe(false);
        });

        it('creates path when setting value on undefined nested path', () => {
            const {result} = renderHook(() => useForm({
                defaultFormData: {},
                submitter: jest.fn(),
            }));

            act(() => {
                result.current.setValue('deeply.nested.value', 'test');
            });

            expect(result.current.formData.deeply.nested.value).toBe('test');
        });
    });
});

describe('commaSeparatedValidator', () => {
    it('returns null for valid comma-separated string', () => {
        expect(commaSeparatedValidator('a,b,c')).toBeUndefined();
    });

    it('returns error when string ends with comma', () => {
        expect(commaSeparatedValidator('a,b,')).toBe('Cannot end with comma');
    });

    it('returns error when string starts with comma', () => {
        expect(commaSeparatedValidator(',a,b')).toBe('Cannot start with comma');
    });

    it('returns error for non-string input', () => {
        expect(commaSeparatedValidator(123)).toBe('Expected a string');
        expect(commaSeparatedValidator(null)).toBe('Expected a string');
    });
});

describe('Form Components', () => {
    const createMockForm = (formData = {}) => {
        const mockForm = {
            disabled: false,
            formData,
            getInputProps: jest.fn(({name, path, validator, type, required, onChange}) => {
                const p = path || name;
                return [{
                    type: type || 'text',
                    disabled: false,
                    value: formData[p] || '',
                    name,
                    onChange: jest.fn(),
                    error: null,
                    required: required ? null : undefined,
                    'data-path': p,
                }, {valid: true, path: p, localSetValue: jest.fn()}];
            }),
            getCustomProps: jest.fn(({name, path}) => {
                const p = path || name;
                return [{
                    disabled: false,
                    value: formData[p],
                    onChange: jest.fn(),
                    'data-path': p,
                }, {valid: true, path: p, localSetValue: jest.fn()}];
            }),
            onSubmit: jest.fn(),
        };
        return mockForm;
    };

    describe('InputForm', () => {
        it('renders with label', () => {
            const form = createMockForm({username: ''});

            renderWithProviders(
                <InputForm
                    form={form}
                    name="username"
                    label="Username"
                />
            );

            expect(screen.getByText('Username')).toBeInTheDocument();
        });

        it('shows required asterisk when required', () => {
            const form = createMockForm({email: ''});

            renderWithProviders(
                <InputForm
                    form={form}
                    name="email"
                    label="Email"
                    required={true}
                />
            );

            expect(form.getInputProps).toHaveBeenCalledWith(
                expect.objectContaining({required: true})
            );
        });

        it('passes placeholder to input', () => {
            const form = createMockForm({name: ''});

            renderWithProviders(
                <InputForm
                    form={form}
                    name="name"
                    label="Name"
                    placeholder="Enter name"
                />
            );

            expect(screen.getByPlaceholderText('Enter name')).toBeInTheDocument();
        });

        it('respects disabled prop', () => {
            const form = createMockForm({field: ''});

            renderWithProviders(
                <InputForm
                    form={form}
                    name="field"
                    label="Field"
                    disabled={true}
                />
            );

            const input = screen.getByRole('textbox');
            expect(input).toBeDisabled();
        });

        it('puts the label and the input inside a single element', () => {
            // A fragment made them two children of whatever contained them, so a grid or flex
            // parent laid the input out beside its label instead of under it.
            const form = createMockForm({file_name_format: ''});

            renderWithProviders(
                <div data-testid="grid">
                    <InputForm
                        form={form}
                        name="file_name_format"
                        label="Video File Format"
                    />
                </div>
            );

            const grid = screen.getByTestId('grid');
            expect(grid.children).toHaveLength(1);
            expect(grid.firstElementChild).toContainElement(screen.getByRole('textbox'));
            expect(grid.firstElementChild).toContainElement(
                screen.getByText(/Video File Format/).closest('label')
            );
        });

        it('renders the label as a block above the input, with the gap FieldLabel uses', () => {
            const form = createMockForm({name: ''});

            renderWithProviders(
                <InputForm
                    form={form}
                    name="name"
                    label="Channel Name"
                />
            );

            const label = screen.getByText(/Channel Name/).closest('label');
            // Both halves of the alignment: without the margin, an InputForm beside a
            // DestinationForm starts its input 4px higher.
            expect(label).toHaveStyle({display: 'block', marginBottom: '4px'});
        });
    });

    describe('NumberInputForm', () => {
        it('renders as number input', () => {
            const form = createMockForm({count: 0});

            renderWithProviders(
                <NumberInputForm
                    form={form}
                    name="count"
                    label="Count"
                />
            );

            expect(form.getInputProps).toHaveBeenCalledWith(
                expect.objectContaining({type: 'number'})
            );
        });

        it('applies min and max constraints', () => {
            const form = createMockForm({value: 5});

            renderWithProviders(
                <NumberInputForm
                    form={form}
                    name="value"
                    label="Value"
                    min={0}
                    max={100}
                />
            );

            const input = screen.getByRole('spinbutton');
            expect(input).toHaveAttribute('min', '0');
            expect(input).toHaveAttribute('max', '100');
        });
    });

    describe('UrlInput', () => {
        it('renders URL input with label', () => {
            const form = createMockForm({url: ''});

            renderWithProviders(
                <UrlInput form={form}/>
            );

            expect(screen.getByText('URL')).toBeInTheDocument();
        });

        it('applies URL type', () => {
            const form = createMockForm({url: ''});

            renderWithProviders(
                <UrlInput form={form}/>
            );

            expect(form.getInputProps).toHaveBeenCalledWith(
                expect.objectContaining({type: 'url'})
            );
        });

        it('is required by default', () => {
            const form = createMockForm({url: ''});

            renderWithProviders(
                <UrlInput form={form}/>
            );

            expect(form.getInputProps).toHaveBeenCalledWith(
                expect.objectContaining({required: true})
            );
        });
    });

    describe('ToggleForm', () => {
        it('renders toggle with label', () => {
            const form = createMockForm({enabled: false});

            renderWithProviders(
                <ToggleForm
                    form={form}
                    name="enabled"
                    label="Enable Feature"
                />
            );

            expect(screen.getByText('Enable Feature')).toBeInTheDocument();
        });

        it('renders with checkbox input', () => {
            const form = createMockForm({active: true});

            renderWithProviders(
                <ToggleForm
                    form={form}
                    name="active"
                    label="Active"
                />
            );

            expect(screen.getByRole('switch')).toBeInTheDocument();
        });
    });

    describe('UrlsTextarea', () => {
        it('renders textarea for multiple URLs', () => {
            const form = createMockForm({urls: ''});

            renderWithProviders(
                <UrlsTextarea form={form}/>
            );

            expect(screen.getByPlaceholderText('Enter one URL per line')).toBeInTheDocument();
        });

        it('calls getInputProps with correct name', () => {
            const form = createMockForm({urls: ''});

            renderWithProviders(
                <UrlsTextarea form={form} name="urls"/>
            );

            expect(form.getInputProps).toHaveBeenCalledWith(
                expect.objectContaining({name: 'urls'})
            );
        });

        it('appends dropped URL via localSetValue on drop', () => {
            // Regression: handleDrop previously called inputAttrs.setValue, which does
            // not exist on the attrs returned by getInputProps. The correct helper is
            // localSetValue.
            const localSetValue = jest.fn();
            const form = {
                disabled: false,
                formData: {urls: 'https://existing.example/'},
                getInputProps: jest.fn(() => [
                    {
                        type: 'text',
                        disabled: false,
                        value: 'https://existing.example/',
                        name: 'urls',
                        onChange: jest.fn(),
                        error: null,
                        'data-path': 'urls',
                    },
                    {valid: true, path: 'urls', localSetValue},
                ]),
                onSubmit: jest.fn(),
            };

            renderWithProviders(<UrlsTextarea form={form}/>);

            const textarea = screen.getByPlaceholderText('Enter one URL per line');
            fireEvent.drop(textarea, {
                dataTransfer: {getData: () => 'https://dropped.example/'},
            });

            expect(localSetValue).toHaveBeenCalledWith(
                'https://existing.example/\nhttps://dropped.example/\n'
            );
        });
    });
});

describe('useForm with rendered fields', () => {
    let consoleErrorSpy;
    let consoleDebugSpy;

    beforeEach(() => {
        consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation(() => {
        });
        consoleDebugSpy = jest.spyOn(console, 'debug').mockImplementation(() => {
        });
    });

    afterEach(() => {
        consoleErrorSpy.mockRestore();
        consoleDebugSpy.mockRestore();
    });

    // Every console.error call as one string, with React's format arguments included.
    const loggedErrors = () => consoleErrorSpy.mock.calls.map(args => args.map(String).join(' '));
    const errorsMatching = (pattern) => loggedErrors().filter(i => pattern.test(i));
    const UPDATE_WHILE_RENDERING = /Cannot update a component/;
    const CONTROLLED_INPUT = /should not be null|uncontrolled input|controlled input/;

    /*
     * React logs "Cannot update a component" once per rendering component name, so a test which
     * asserts it is absent renders fields under a name no other test uses; with a shared name it
     * could not fail after another test had.
     */
    const namedTextField = (displayName) => {
        const Field = ({form, name, label, required = false}) => {
            const [inputProps] = form.getInputProps({name, required});
            return <label>{label}<input {...inputProps} value={inputProps.value ?? ''}/></label>;
        };
        Field.displayName = displayName;
        return Field;
    };

    const namedArrayField = (displayName) => {
        const Field = ({form, name}) => {
            const [inputProps] = form.getCustomProps({name, type: 'array'});
            return <span data-testid={name}>{JSON.stringify(inputProps.value)}</span>;
        };
        Field.displayName = displayName;
        return Field;
    };

    // A form with a required `name`, an optional `note` and an array `tags`; none has a default.
    function TestForm({
                          submitter = jest.fn(), defaultFormData = {}, TextField = InputForm,
                          ArrayField = namedArrayField('SharedArrayField'), children = null,
                          fetcher = undefined,
                      }) {
        const form = useForm({defaultFormData, submitter, fetcher});
        return <>
            <TextField form={form} name='name' label='Name' required={true}/>
            <TextField form={form} name='note' label='Note'/>
            <ArrayField form={form} name='tags'/>
            {children ? children(form) : null}
            <button disabled={!form.ready} onClick={form.onSubmit}>Save</button>
            <span data-testid='form-data'>{JSON.stringify(form.formData)}</span>
        </>;
    }

    // Holds its own state, so opening it renders its field without the form's owner rendering.
    function LateFields({form, Field}) {
        const [open, setOpen] = React.useState(false);
        return <>
            <button onClick={() => setOpen(!open)}>Toggle Late</button>
            {open && <Field form={form} name='extra' label='Extra' required={true}/>}
        </>;
    }

    const saveButton = () => screen.getByRole('button', {name: 'Save'});
    const nameInput = () => screen.getByLabelText(/Name/);
    const toggleLate = async () => {
        // The late field reaches the form in a microtask, which an async act waits for.
        await act(async () => {
            fireEvent.click(screen.getByRole('button', {name: 'Toggle Late'}));
        });
    };

    /*
     * This is the only test in this file which can catch React's null-value and
     * uncontrolled-to-controlled warnings: React logs each of them once per test file.  No
     * earlier test may render an <input> with a null value.
     */
    it('InputForm logs no controlled-input warning for a path without a value', async () => {
        renderWithProviders(<TestForm/>);
        expect(nameInput()).toHaveValue('');
        fireEvent.change(nameInput(), {target: {value: 'abc'}});
        await waitFor(() => expect(nameInput()).toHaveValue('abc'));

        expect(errorsMatching(CONTROLLED_INPUT)).toEqual([]);
    });

    it('registers fields without updating the form owner during their render', async () => {
        renderWithProviders(<TestForm TextField={namedTextField('MountTextField')}
                                      ArrayField={namedArrayField('MountArrayField')}/>);
        fireEvent.change(nameInput(), {target: {value: 'abc'}});
        await waitFor(() => expect(saveButton()).toBeEnabled());

        expect(errorsMatching(UPDATE_WHILE_RENDERING)).toEqual([]);
    });

    it('registers fields without updating the form owner during their render in StrictMode', async () => {
        renderWithProviders(<React.StrictMode>
            <TestForm TextField={namedTextField('StrictTextField')}
                      ArrayField={namedArrayField('StrictArrayField')}/>
        </React.StrictMode>);
        await waitFor(() => expect(saveButton()).toBeDisabled());
        fireEvent.change(nameInput(), {target: {value: 'abc'}});
        await waitFor(() => expect(saveButton()).toBeEnabled());

        expect(errorsMatching(UPDATE_WHILE_RENDERING)).toEqual([]);
    });

    it('is not ready while a required field is empty and ready once it is filled', async () => {
        renderWithProviders(<TestForm/>);
        await waitFor(() => expect(saveButton()).toBeDisabled());

        fireEvent.change(nameInput(), {target: {value: 'abc'}});
        await waitFor(() => expect(saveButton()).toBeEnabled());

        fireEvent.change(nameInput(), {target: {value: ''}});
        await waitFor(() => expect(saveButton()).toBeDisabled());
    });

    it('submits null for an untouched field and an empty array for an untouched array field', async () => {
        const submitter = jest.fn();
        renderWithProviders(<TestForm submitter={submitter}/>);
        fireEvent.change(nameInput(), {target: {value: 'abc'}});
        await waitFor(() => expect(saveButton()).toBeEnabled());

        await act(async () => {
            fireEvent.click(saveButton());
        });

        expect(submitter).toHaveBeenCalledTimes(1);
        expect(submitter).toHaveBeenCalledWith({name: 'abc', note: null, tags: []});
    });

    it('gives an array field an empty array on its first render', () => {
        const values = [];

        function RecordingField({form}) {
            const [inputProps] = form.getCustomProps({name: 'tags', type: 'array'});
            values.push(inputProps.value);
            return null;
        }

        renderWithProviders(<TestForm ArrayField={RecordingField}/>);

        expect(values[0]).toEqual([]);
    });

    it('does not change the defaultFormData object it was given', async () => {
        const defaultFormData = {name: 'abc', settings: {depth: 1}};

        function NestedField({form}) {
            const [inputProps] = form.getCustomProps({name: 'title', path: 'settings.title'});
            return <span>{String(inputProps.value)}</span>;
        }

        renderWithProviders(<TestForm defaultFormData={defaultFormData}>
            {form => <NestedField form={form}/>}
        </TestForm>);
        await waitFor(() => expect(screen.getByTestId('form-data')).toHaveTextContent(
            JSON.stringify({name: 'abc', settings: {depth: 1, title: null}, note: null, tags: []})));

        expect(defaultFormData).toEqual({name: 'abc', settings: {depth: 1}});
    });

    it.each([[null], [0], ['']])(
        'gives a nested field its default when its parent is %p, and then stops rendering',
        async (parent) => {
            // An edited record can carry null where the form's defaults have an object.
            const defaultFormData = {name: 'abc', settings: parent};

            function NestedField({form}) {
                const [inputProps] = form.getCustomProps({name: 'title', path: 'settings.title'});
                return <span>{String(inputProps.value)}</span>;
            }

            renderWithProviders(<TestForm defaultFormData={defaultFormData}>
                {form => <NestedField form={form}/>}
            </TestForm>);
            await waitFor(() => expect(screen.getByTestId('form-data')).toHaveTextContent(
                JSON.stringify({name: 'abc', settings: {title: null}, note: null, tags: []})));

            expect(errorsMatching(/Maximum update depth exceeded/)).toEqual([]);
            expect(defaultFormData).toEqual({name: 'abc', settings: parent});
        });

    it.each([[undefined], [null]])(
        'gives fields their defaults and keeps the first typed value when the fetcher resolves %p',
        async (fetched) => {
            // The form of a new record has a fetcher which has nothing to fetch.
            const fetcher = jest.fn().mockResolvedValue(fetched);

            renderWithProviders(<TestForm fetcher={fetcher}/>);
            // The fetched value replaces the form data, wait for that before reading it.
            await act(async () => {
                await fetcher.mock.results[0].value;
            });
            expect(screen.getByTestId('form-data')).toHaveTextContent(
                JSON.stringify({name: null, note: null, tags: []}));

            fireEvent.change(nameInput(), {target: {value: 'a'}});
            await waitFor(() => expect(screen.getByTestId('form-data')).toHaveTextContent(
                JSON.stringify({name: 'a', note: null, tags: []})));
            expect(nameInput()).toHaveValue('a');
            expect(fetcher).toHaveBeenCalledTimes(1);
        });

    it('requires a field which mounts without the form owner rendering, and updates no owner during its render',
        async () => {
            const LateField = namedTextField('LateTextField');
            renderWithProviders(<TestForm defaultFormData={{name: 'abc'}}>
                {form => <LateFields form={form} Field={LateField}/>}
            </TestForm>);
            await waitFor(() => expect(saveButton()).toBeEnabled());

            await toggleLate();
            expect(saveButton()).toBeDisabled();
            expect(screen.getByTestId('form-data')).toHaveTextContent('"extra":null');

            fireEvent.change(screen.getByLabelText(/Extra/), {target: {value: 'more'}});
            await waitFor(() => expect(saveButton()).toBeEnabled());

            expect(errorsMatching(UPDATE_WHILE_RENDERING)).toEqual([]);
        });

    it('still requires a field after it unmounts', async () => {
        renderWithProviders(<TestForm defaultFormData={{name: 'abc'}}>
            {form => <LateFields form={form} Field={InputForm}/>}
        </TestForm>);
        await toggleLate();
        expect(saveButton()).toBeDisabled();

        await toggleLate();

        expect(screen.queryByLabelText(/Extra/)).not.toBeInTheDocument();
        expect(saveButton()).toBeDisabled();
    });
});

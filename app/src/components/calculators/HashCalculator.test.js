import React from "react";
import {fireEvent, screen, waitFor, within} from "@testing-library/react";
import {renderWithProviders} from "../../test-utils";
import {HashCalculator} from "./HashCalculator";
import * as hashing from "./hashing";

const SHA256 = 'b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9';
const MD5 = '5eb63bbbe01eeed093cb22bb8f5acdc3';

const dropFiles = (files) => {
    fireEvent.change(screen.getByTestId('hash-file-input'), {target: {files}});
};

const helloWorld = () => new File(['hello world'], 'hello.txt', {type: 'text/plain'});

describe('HashCalculator', () => {
    test('hashes a dropped file with SHA-256 by default', async () => {
        renderWithProviders(<HashCalculator/>);
        expect(screen.getByLabelText('SHA-256')).toBeChecked();
        expect(screen.getByLabelText('MD5')).not.toBeChecked();

        dropFiles([helloWorld()]);

        expect(await screen.findByTestId('digest-sha256')).toHaveTextContent(SHA256);
        expect(screen.queryByTestId('digest-md5')).not.toBeInTheDocument();
        expect(screen.getByText('hello.txt')).toBeInTheDocument();
    });

    test('hashes each dropped file with every checked algorithm', async () => {
        renderWithProviders(<HashCalculator/>);
        fireEvent.click(screen.getByLabelText('MD5'));

        dropFiles([helloWorld(), new File([''], 'empty.txt')]);

        await waitFor(() => expect(screen.getAllByTestId('digest-md5')).toHaveLength(2));
        const [hello, empty] = screen.getAllByTestId('hash-file-result');
        expect(within(hello).getByTestId('digest-md5')).toHaveTextContent(MD5);
        expect(within(hello).getByTestId('digest-sha256')).toHaveTextContent(SHA256);
        expect(within(empty).getByTestId('digest-md5')).toHaveTextContent('d41d8cd98f00b204e9800998ecf8427e');
    });

    test('a matching checksum is reported as a match', async () => {
        renderWithProviders(<HashCalculator/>);
        fireEvent.change(screen.getByLabelText(/verify a checksum/i), {target: {value: `${SHA256}  hello.txt`}});
        expect(screen.getByText('Detected SHA-256.')).toBeInTheDocument();

        dropFiles([helloWorld()]);

        expect(await screen.findByText('Match')).toBeInTheDocument();
    });

    test('a different checksum is reported as a mismatch', async () => {
        renderWithProviders(<HashCalculator/>);
        fireEvent.change(screen.getByLabelText(/verify a checksum/i), {target: {value: 'f'.repeat(64)}});

        dropFiles([helloWorld()]);

        expect(await screen.findByText('Mismatch')).toBeInTheDocument();
        expect(screen.queryByText('Match')).not.toBeInTheDocument();
    });

    test('a checksum of an unchecked algorithm is still hashed and verified', async () => {
        renderWithProviders(<HashCalculator/>);
        fireEvent.change(screen.getByLabelText(/verify a checksum/i), {target: {value: MD5.toUpperCase()}});
        expect(screen.getByLabelText('MD5')).not.toBeChecked();

        dropFiles([helloWorld()]);

        expect(await screen.findByText('Match')).toBeInTheDocument();
        expect(screen.getByTestId('digest-md5')).toHaveTextContent(MD5);
    });

    test('an unrecognized checksum is explained', () => {
        renderWithProviders(<HashCalculator/>);
        fireEvent.change(screen.getByLabelText(/verify a checksum/i), {target: {value: 'abc123'}});
        expect(screen.getByText(/not a recognized checksum/i)).toBeInTheDocument();
    });

    test('a checksum pasted after hashing asks to hash again, which verifies it', async () => {
        renderWithProviders(<HashCalculator/>);
        dropFiles([helloWorld()]);
        await screen.findByTestId('digest-sha256');

        fireEvent.change(screen.getByLabelText(/verify a checksum/i), {target: {value: MD5}});
        expect(screen.getByText(/was not hashed with MD5/i)).toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', {name: /hash again/i}));

        expect(await screen.findByText('Match')).toBeInTheDocument();
        expect(screen.getByTestId('digest-md5')).toHaveTextContent(MD5);
        expect(screen.getAllByTestId('hash-file-result')).toHaveLength(1);
    });

    test('files can be removed and cleared', async () => {
        renderWithProviders(<HashCalculator/>);
        dropFiles([helloWorld(), new File(['x'], 'x.txt')]);
        await waitFor(() => expect(screen.getAllByTestId('digest-sha256')).toHaveLength(2));

        fireEvent.click(screen.getByRole('button', {name: 'Remove hello.txt'}));
        expect(screen.queryByText('hello.txt')).not.toBeInTheDocument();
        expect(screen.getByText('x.txt')).toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', {name: /clear/i}));
        expect(screen.queryByTestId('hash-file-result')).not.toBeInTheDocument();
    });

    test('nothing can be hashed with no algorithm checked', () => {
        renderWithProviders(<HashCalculator/>);
        fireEvent.click(screen.getByLabelText('SHA-256'));
        expect(screen.getByText(/check at least one algorithm/i)).toBeInTheDocument();
    });
});

describe('HashCalculator queue', () => {
    // Hold each hashFile call open until the test resolves it, recording what it was asked to do.
    let calls;
    beforeEach(() => {
        calls = [];
        jest.spyOn(hashing, 'hashFile').mockImplementation((file, algorithms, options) => new Promise(resolve => {
            calls.push({file, algorithms, options, resolve});
        }));
    });
    afterEach(() => jest.restoreAllMocks());

    test('a queued file is hashed with the algorithms checked when its turn comes', async () => {
        renderWithProviders(<HashCalculator/>);
        dropFiles([helloWorld(), new File(['x'], 'x.txt')]);
        await waitFor(() => expect(calls).toHaveLength(1));

        // x.txt is still waiting while hello.txt hashes; check MD5 now.
        fireEvent.click(screen.getByLabelText('MD5'));
        calls[0].resolve({sha256: SHA256});

        await waitFor(() => expect(calls).toHaveLength(2));
        expect(calls[0].algorithms).toEqual(['sha256']);
        expect(calls[1].file.name).toBe('x.txt');
        expect(calls[1].algorithms).toEqual(['md5', 'sha256']);
    });

    test('leaving the calculator cancels the file being hashed', async () => {
        const {unmount} = renderWithProviders(<HashCalculator/>);
        dropFiles([helloWorld()]);
        await waitFor(() => expect(calls).toHaveLength(1));
        expect(calls[0].options.isCancelled()).toBe(false);

        unmount();

        expect(calls[0].options.isCancelled()).toBe(true);
    });
});

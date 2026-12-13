import {createHash} from "crypto";
import {ALGORITHMS, algorithmForChecksum, CHUNK_SIZE, hashFile, HashCancelled, normalizeChecksum} from "./hashing";

// Reference digests of "hello world", from openssl and Python's zlib.
const HELLO_WORLD = {
    crc32: '0d4a1185',
    md5: '5eb63bbbe01eeed093cb22bb8f5acdc3',
    sha1: '2aae6c35c94fcfb415dbe95f408b9ce91ee846ed',
    sha256: 'b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9',
    sha384: 'fdbd8e75a67f29f701a4e040385e2e23986303ea10239211af907fcbb83578b3e417cb71ce646efd0819dd8c088de1bd',
    sha512: '309ecc489c12d6eb4cc40f50c902f2b4d0ed77ee511a7c7a9bcd3ca86d4cd86f989dd35bc5ff499670da34255b45b0cfd830e81f605dcf7dc5542e93ae9cd76f',
};

describe('hashFile', () => {
    test('every algorithm produces the reference digest', async () => {
        const file = new File(['hello world'], 'hello.txt');
        const digests = await hashFile(file, ALGORITHMS.map(a => a.key));
        expect(digests).toEqual(HELLO_WORLD);
    });

    test('only the requested algorithms are computed', async () => {
        const file = new File(['hello world'], 'hello.txt');
        expect(await hashFile(file, ['md5'])).toEqual({md5: HELLO_WORLD.md5});
    });

    test('a file spanning several chunks hashes the same as hashing it whole', async () => {
        const size = CHUNK_SIZE * 2 + 123;
        const bytes = new Uint8Array(size);
        for (let i = 0; i < size; i++) {
            bytes[i] = (i * 31) % 251;
        }
        const progress = [];
        const digests = await hashFile(new File([bytes], 'big.bin'), ['sha256', 'md5'],
            {onProgress: b => progress.push(b)});
        expect(digests.sha256).toBe(createHash('sha256').update(bytes).digest('hex'));
        expect(digests.md5).toBe(createHash('md5').update(bytes).digest('hex'));
        // Read in three slices, never the whole file at once.
        expect(progress).toEqual([CHUNK_SIZE, CHUNK_SIZE * 2, size]);
    });

    test('an empty file hashes to the empty-input digest', async () => {
        const digests = await hashFile(new File([], 'empty'), ['sha256']);
        expect(digests.sha256).toBe(createHash('sha256').digest('hex'));
    });

    test('cancelling stops hashing', async () => {
        const file = new File(['hello world'], 'hello.txt');
        await expect(hashFile(file, ['sha256'], {isCancelled: () => true})).rejects.toBeInstanceOf(HashCancelled);
    });
});

describe('normalizeChecksum', () => {
    test.each([
        [HELLO_WORLD.sha256, HELLO_WORLD.sha256],
        [`  ${HELLO_WORLD.md5.toUpperCase()}  `, HELLO_WORLD.md5],
        [`${HELLO_WORLD.sha256}  wrolpi.iso`, HELLO_WORLD.sha256],
        [`${HELLO_WORLD.sha1} *wrolpi.iso`, HELLO_WORLD.sha1],
        ['', null],
        ['not a hash', null],
        ['abc123', null],  // Hex, but no algorithm has this length.
        ['z'.repeat(64), null],
    ])('%j -> %j', (text, expected) => {
        expect(normalizeChecksum(text)).toBe(expected);
    });
});

test('each algorithm is identified by the length of its digest', () => {
    Object.entries(HELLO_WORLD).forEach(([key, digest]) => {
        expect(algorithmForChecksum(digest).key).toBe(key);
    });
    expect(new Set(ALGORITHMS.map(a => a.hexLength)).size).toBe(ALGORITHMS.length);
});

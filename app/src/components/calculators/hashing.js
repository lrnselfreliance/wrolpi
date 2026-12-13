import {createCRC32, createMD5, createSHA1, createSHA256, createSHA384, createSHA512} from "hash-wasm";

// Files are read in slices of this size, so memory use stays flat no matter how large the file is
// (a multi-gigabyte ISO must not be read whole into RAM on a Raspberry Pi).
export const CHUNK_SIZE = 8 * 1024 * 1024;

// `hexLength` is the length of the hex digest; it identifies a pasted checksum's algorithm.
// Every hexLength must be unique.
export const ALGORITHMS = [
    {key: 'crc32', label: 'CRC32', create: createCRC32, hexLength: 8},
    {key: 'md5', label: 'MD5', create: createMD5, hexLength: 32},
    {key: 'sha1', label: 'SHA-1', create: createSHA1, hexLength: 40},
    {key: 'sha256', label: 'SHA-256', create: createSHA256, hexLength: 64},
    {key: 'sha384', label: 'SHA-384', create: createSHA384, hexLength: 96},
    {key: 'sha512', label: 'SHA-512', create: createSHA512, hexLength: 128},
];

export const DEFAULT_ALGORITHMS = ['sha256'];

export class HashCancelled extends Error {
    constructor() {
        super('Hashing was cancelled');
        this.name = 'HashCancelled';
    }
}

/**
 * Normalize a pasted checksum.  Accepts a bare hex digest, or a line of a checksum file
 * ("<hex>  <filename>", as written by sha256sum), and returns the lowercase hex digest, or null when
 * the text holds no digest of a known length.
 */
export const normalizeChecksum = (text) => {
    if (!text) {
        return null;
    }
    const first = text.trim().split(/\s+/)[0].replace(/^\*/, '').toLowerCase();
    if (!/^[0-9a-f]+$/.test(first)) {
        return null;
    }
    return algorithmForChecksum(first) ? first : null;
}

/** The algorithm whose digest length matches this hex checksum, or undefined. */
export const algorithmForChecksum = (hex) => ALGORITHMS.find(a => a.hexLength === hex?.length);

// Blob.arrayBuffer() is missing from older browsers (Safari before 14), so fall back to FileReader.
const readBlob = (blob) => {
    if (typeof blob.arrayBuffer === 'function') {
        return blob.arrayBuffer();
    }
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(reader.error);
        reader.readAsArrayBuffer(blob);
    });
}

/**
 * Hash a File (or Blob) with each of the requested algorithms in one pass over its contents.
 *
 * @param file The File to hash.
 * @param algorithmKeys Keys from ALGORITHMS.
 * @param onProgress Called with the count of bytes hashed after each chunk.
 * @param isCancelled Checked between chunks; when it returns true, HashCancelled is thrown.
 * @returns An object mapping each algorithm key to its lowercase hex digest.
 */
export const hashFile = async (file, algorithmKeys, {onProgress, isCancelled} = {}) => {
    const algorithms = ALGORITHMS.filter(a => algorithmKeys.includes(a.key));
    const hashers = await Promise.all(algorithms.map(a => a.create()));
    hashers.forEach(h => h.init());

    let offset = 0;
    while (offset < file.size) {
        if (isCancelled && isCancelled()) {
            throw new HashCancelled();
        }
        const end = Math.min(offset + CHUNK_SIZE, file.size);
        const chunk = new Uint8Array(await readBlob(file.slice(offset, end)));
        hashers.forEach(h => h.update(chunk));
        offset = end;
        if (onProgress) {
            onProgress(offset);
        }
    }
    if (isCancelled && isCancelled()) {
        throw new HashCancelled();
    }

    const digests = {};
    algorithms.forEach((a, idx) => {
        digests[a.key] = hashers[idx].digest('hex');
    });
    return digests;
}

# Hash Calculator

The Hash calculator computes the checksums (hashes) of files. Use it to check that a download is complete and
was not corrupted, or that a copy on another drive matches the original. It works completely offline.

> To open it, click **More** → **Calculators** → **Hash**, then drop files onto the box (or click it to pick
> files).

![The Hash calculator verifying a download](hash-verify.png)

The files are read by your browser and **never leave your device**; nothing is uploaded to the WROLPi. Files are
hashed one at a time, and each shows its progress and speed while it is hashed. Large files are fine: they are
read in small pieces, so even a multi-gigabyte disk image will not run your device out of memory.

Nothing is saved. Reload the page and the results are gone.

## Algorithms

Check the algorithms you want before dropping files. Only **SHA-256** is checked to start; every extra
algorithm makes hashing a large file slower.

| Algorithm | Length | Notes |
|---|---|---|
| CRC32 | 8 characters | Fast, but only detects accidental damage. Used by ZIP and SFV files. |
| MD5 | 32 characters | Common on older download pages. |
| SHA-1 | 40 characters | Common on older download pages. |
| SHA-256 | 64 characters | The most common today (e.g. Linux and Raspberry Pi images). |
| SHA-384 | 96 characters | Used by some vendors. |
| SHA-512 | 128 characters | Used by some vendors. |

If you check another algorithm after files are hashed, click **Hash again** to hash them with it.

## Verifying a download

Most download pages publish a checksum next to the file. To check your copy:

> Copy the published checksum, paste it into **Verify a checksum**, then drop the file.

The calculator recognizes the algorithm from the checksum's length (shown under the field, e.g. "Detected
SHA-256"), and hashes the file with it even if that algorithm is not checked. Each file then shows:

* **Match** – the file is identical to the one the checksum was made from.
* **Mismatch** – the file differs. Download it again; do not use it.

You can paste a line straight from a checksum file such as `SHA256SUMS` (`<checksum>  <file name>`); only the
checksum is used. Upper or lower case does not matter.

If you paste a checksum after the files were already hashed, click **Hash again** to check them.

**Warning!** A checksum only proves the file matches the checksum. If both come from the same untrusted place,
an attacker could have changed both.

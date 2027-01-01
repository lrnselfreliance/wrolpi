# Security Policy

## Reporting a Vulnerability

Please report security vulnerabilities by email, not in a public issue or pull request:

**roland [at] wrolpi [dot] org**

Replace `[at]` with `@` and `[dot]` with `.`, and put "WROLPi security" in the subject.

Please include:

* The WROLPi version (shown on the Settings page, and in `wrolpi/version.txt`), or the commit.
* How WROLPi is installed: Raspberry Pi image, Debian, or Docker.
* The steps to reproduce the problem, and what an attacker gains from it.
* Whether you plan to publish the report, and when.

You will get a reply when the report has been read. Please allow time for a fix to be released before you
publish the details; WROLPi is maintained by volunteers.

## Supported Versions

Only the [latest release](https://github.com/lrnselfreliance/wrolpi/releases/latest) and the `master` branch
receive security fixes. Fixes are not backported to older releases.

## What Is a Vulnerability

WROLPi is built to be "secure as a bookshelf in your home": anyone who can reach a WROLPi on its network can use
it, in the same way anyone in your home can take a book from the shelf. It has no user accounts and no
passwords, and it is meant for a private network, not the public Internet.

Because of this, these are expected, and are not vulnerabilities:

* A person on the same network uses WROLPi without logging in.
* A person on the same network adds, changes or deletes files in the media directory through WROLPi.

These are vulnerabilities, and reports of them are welcome:

* Running commands or code on the device or in a container.
* Reading or writing files outside the media directory.
* Anything a web page, feed, or file that WROLPi downloads or imports can do to the device beyond being saved.
* Anything that works from outside the network WROLPi is on.

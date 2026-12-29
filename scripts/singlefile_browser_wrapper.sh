#!/bin/sh
# Runs the browser for single-file with stderr discarded, and without --single-process.
#
# single-file spawns the browser with piped stderr that it never reads; under Deno >= 2.3 this
# kills the browser during startup (the CDP port never opens and single-file fails with
# "tcp connect error: Connection refused").  WROLPi passes this wrapper as the
# --browser-executable-path and provides the real browser via WROLPI_BROWSER.
#
# single-file always adds --single-process and has no option to leave it out.  Chromium does not
# support that mode: Chromium 150 stops answering the DevTools protocol once a page has loaded,
# so single-file's own load and capture limits never fire and the capture never finishes.
for arg in "$@"; do
    shift
    [ "$arg" = "--single-process" ] || set -- "$@" "$arg"
done
exec "${WROLPI_BROWSER}" "$@" 2>/dev/null

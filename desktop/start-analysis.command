#!/bin/zsh
# Start the local research worker and open its own, verified workspace.
set -eu
umask 077
cd "${0:A:h}/.."
./trade start --reader --fetch-daily --require-active
exec /usr/bin/open 'http://127.0.0.1:8769/'

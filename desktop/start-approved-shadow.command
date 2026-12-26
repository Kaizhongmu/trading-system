#!/bin/zsh
# Explicit request only. Previous modes and the independent reviewers stay in control.
set -eu
umask 077
cd "${0:A:h}/.."
./trade start --reader --fetch-daily --minute-stream --prior-producer --feature-producer --approved-shadow --require-active
exec /usr/bin/open 'http://127.0.0.1:8769/#live'

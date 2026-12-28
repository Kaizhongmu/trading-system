#!/bin/zsh
# Explicit request only. Previous modes and the independent reviewers stay in control.
set -eu
umask 077
cd "${0:A:h}/.."
for option in "$@"; do
    case "$option" in
        --reader|--no-reader|--fetch-daily|--no-fetch-daily|--subscription|--no-subscription) ;;
        --public-filings|--no-public-filings|--collect-originals|--no-collect-originals) ;;
        --agent1-search|--no-agent1-search|--agent2-search|--no-agent2-search) ;;
        --agent3-search|--no-agent3-search|--learning-search|--no-learning-search) ;;
        *) print -u2 '此入口仅接受只读资料开关。'; exit 2 ;;
    esac
done
./trade start --reader --fetch-daily --minute-stream --prior-producer --feature-producer --approved-shadow --require-active "$@"
exec /usr/bin/open 'http://127.0.0.1:8769/#live'

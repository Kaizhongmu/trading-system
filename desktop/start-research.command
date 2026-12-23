#!/bin/zsh
set -eu
umask 077
cd "${0:A:h}/.."
export PYTHONPATH="$PWD/src:$PWD"
local_folder='本机上线'
exec python3 -B -m desktop.browser_desk "$PWD/../$local_folder/网页版/配置.json" --open

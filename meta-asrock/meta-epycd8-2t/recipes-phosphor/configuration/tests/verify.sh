#!/usr/bin/env bash
# Build the same host-side schema checker used by the pinned Entity Manager.
# Set SENSOR_SOURCES to a directory with the four matching tarballs for offline use.
set -euo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
config="$here/../entity-manager/epycd8-2t-qemu.json"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

unpack_source() {
    local project=$1 commit=$2 checksum=$3 name=${1##*/}
    local archive="$work/$name.tar.gz"
    if [[ -n "${SENSOR_SOURCES:-}" ]]; then
        archive="$SENSOR_SOURCES/$name.tar.gz"
    else
        curl -fsSL --retry 2 "https://codeload.github.com/$project/tar.gz/$commit" -o "$archive"
    fi
    printf '%s  %s\n' "$checksum" "$archive" | sha256sum --check -
    mkdir "$work/$name"
    tar -xzf "$archive" --strip-components=1 -C "$work/$name"
}

unpack_source openbmc/entity-manager 9a53d9c0b6fa49ae4550ee28c2dd214125e3060d \
    912c44ea65a3069c2b5d6a91223b6de510bd52dd526f91bce07859eb23d625d9
unpack_source openbmc/dbus-sensors 7bdd7bbccb146fae9d1b880f06bf314987566a92 \
    363ff6ac7f00937ffa8463ed610d8e210d0afa88f37d872fbdc60a44d3e67261
unpack_source tristanpenman/valijson 5eac4b66f20b2c189ae40281c29e71cf39a958ec \
    8b68741da04708c806d07a5a5fd181d3fb801aa161d7f65f45d7a3cc1b0c98ee
unpack_source nlohmann/json 55f93686c01528224f448c19128836e7df245f72 \
    67f4cdd9ca930c9c1e130af4a437c7fc98fab77a2846fc2d2a14b4943831f8ef

cd "$work"
em=entity-manager/src/entity_manager
g++ -std=c++23 -pthread -DEM_SOURCE_ROOT="\"$PWD/entity-manager\"" \
    -Ivalijson/include -Ijson/include "$em"/{config_validation,validate_configs}.cpp \
    -o validate-configs
./validate-configs --config "$config"
g++ -std=c++23 -Ijson/include -I"$em" "$here/check-probe.cpp" "$em/probe_lexer.cpp" -o check-probe
./check-probe "$config"
grep -Fq '{"LM75A", I2CDeviceType{"lm75a", true}}' dbus-sensors/src/hwmon-temp/HwmonTempMain.cpp

# The lexer should distinguish a valid but inactive record, and the schema
# must reject an unknown sensor type, an integer address and a boolean probe.
sed 's/"TRUE"/"FALSE"/' "$config" > inactive.json
if ./check-probe inactive.json; then echo 'Accepted inactive probe' >&2; exit 1; fi
for change in 's/"LM75A"/"TMP105"/' 's/"0x4d"/77/' 's/"TRUE"/true/'; do
    sed "$change" "$config" > invalid.json
    result=0
    ./validate-configs --config invalid.json > invalid.log 2>&1 || result=$?
    if [[ $result -ne 1 ]] || ! grep -Fq 'failed validation' invalid.log; then
        echo "Unexpected schema result for $change" >&2
        cat invalid.log >&2
        exit 1
    fi
done
echo 'Passed Entity Manager schema, probe, hwmon type and negative checks'

FILESEXTRAPATHS:prepend := "${THISDIR}/${BPN}:"
EPYCD8_SENSOR_CONFIG = "${@'epycd8-2t-full.json' if d.getVar('EPYCD8_FULL') == '1' else 'epycd8-2t-qemu.json'}"
SRC_URI:append:epycd8-2t = " file://${EPYCD8_SENSOR_CONFIG}"
SRC_URI:append:epycd8-2t = "${@' file://board_sensors.py' if d.getVar('EPYCD8_BOARD') == '1' else ''}"
PACKAGE_ARCH:epycd8-2t = "${MACHINE_ARCH}"

# No FRU EEPROM scanning, GPIO presence daemon, or device-tree VPD parser.
PACKAGECONFIG:epycd8-2t = ""

do_install:append:epycd8-2t() {
    # The build installs hundreds of unrelated chassis configurations by
    # default. Keep only the selected board record, plus the schemas.
    confdir="${D}${datadir}/${BPN}/configurations"
    rm -rf "$confdir"
    if [ "${EPYCD8_BOARD}" = 1 ]; then
        install -d "$confdir"
        ${PYTHON} "${UNPACKDIR}/board_sensors.py" "${UNPACKDIR}/${EPYCD8_SENSOR_CONFIG}" \
            "$confdir/epycd8-2t-board.json" ${@'--hardware' if d.getVar('EPYCD8_HARDWARE') == '1' else ''}
    else
        install -D -m 0644 "${UNPACKDIR}/${EPYCD8_SENSOR_CONFIG}" "$confdir/${EPYCD8_SENSOR_CONFIG}"
    fi
}

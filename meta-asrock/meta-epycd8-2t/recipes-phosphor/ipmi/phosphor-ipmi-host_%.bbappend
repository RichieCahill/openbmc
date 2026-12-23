PACKAGECONFIG:append:epycd8-2t = "${@' dynamic-sensors' if d.getVar('EPYCD8_BOARD') == '1' else ''}"
FILESEXTRAPATHS:prepend := "${THISDIR}/${BPN}:"
SRC_URI:append:epycd8-2t = "${@' file://0001-Refresh-the-sensor-tree-before-counting-SDRs.patch' if d.getVar('EPYCD8_BOARD') == '1' else ''}"

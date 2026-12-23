FILESEXTRAPATHS:prepend:epycd8-2t := "${THISDIR}/${BPN}:"
SRC_URI:append:epycd8-2t = "${@' file://0001-Read-the-dedicated-EPYCD8-MAC.patch' if d.getVar('EPYCD8_NETWORK') == '1' else ''}"
SRC_URI:append:epycd8-2t = " file://0002-Leave-the-EPYCD8-button-pads-unclaimed.patch"

EPYCD8_BOARD_BOOT = " \
    file://0003-Align-EPYCD8-DDR4-and-ECC.patch \
    file://0006-EPYCD8-start-fans.patch \
"
SRC_URI:append:epycd8-2t = "${@d.getVar('EPYCD8_BOARD_BOOT') if d.getVar('EPYCD8_BOARD') == '1' else ''}"
SRC_URI:append:epycd8-2t = "${@' file://0007-EPYCD8-signal-MAC-fallback.patch' if d.getVar('EPYCD8_HARDWARE') == '1' else ''}"

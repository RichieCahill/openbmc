FILESEXTRAPATHS:prepend:epycd8-2t := "${THISDIR}/${BPN}:"

SRC_URI:append:epycd8-2t = " \
    file://0001-ARM-dts-aspeed-add-epycd8-2t-qemu.patch \
    file://${@'epycd8-full.cfg' if d.getVar('EPYCD8_FULL') == '1' else 'epycd8-2t.cfg'} \
"

SRC_URI:append:epycd8-2t = "${@' file://0002-ARM-dts-enable-QEMU-RGMII.patch' if d.getVar('EPYCD8_NETWORK') == '1' else ''}"
SRC_URI:append:epycd8-2t = "${@' file://0003-ARM-dts-enable-EPYCD8-full.patch' if d.getVar('EPYCD8_FULL') == '1' else ''}"
SRC_URI:append:epycd8-2t = "${@' file://0004-Preserve-EPYCD8-PHY-timing.patch' if d.getVar('EPYCD8_NETWORK') == '1' else ''}"
SRC_URI:append:epycd8-2t = "${@' file://0005-EPYCD8-front-panel-handoff.patch' if d.getVar('EPYCD8_PANEL') == '1' else ''}"
SRC_URI:append:epycd8-2t = "${@' file://0006-EPYCD8-board-kcs.patch file://0007-EPYCD8-board-sensors.patch file://0008-Guard-EPYCD8-cooling.patch' if d.getVar('EPYCD8_BOARD') == '1' else ''}"

FILESEXTRAPATHS:prepend:epycd8-2t := "${THISDIR}/${BPN}:"

SRC_URI:append:epycd8-2t = " \
    file://0001-ARM-dts-aspeed-add-epycd8-2t-qemu.patch \
    file://epycd8-2t.cfg \
"

SRC_URI:append:epycd8-2t = "${@' file://0002-ARM-dts-enable-QEMU-RGMII.patch' if d.getVar('EPYCD8_NETWORK') == '1' else ''}"

FILESEXTRAPATHS:prepend:epycd8-2t := "${THISDIR}/${BPN}:"
SRC_URI:append:epycd8-2t = "${@' file://0001-Read-the-dedicated-EPYCD8-MAC.patch' if d.getVar('EPYCD8_NETWORK') == '1' else ''}"
SRC_URI:append:epycd8-2t = " file://0002-Leave-the-EPYCD8-button-pads-unclaimed.patch"

FILESEXTRAPATHS:prepend:epycd8-2t := "${THISDIR}/${BPN}:"
PACKAGECONFIG:append:epycd8-2t = "${@' verify_signature' if d.getVar('EPYCD8_NETWORK') == '1' else ''}"
EPYCD8_UPDATE_PATCHES = " \
    file://0001-Require-authenticated-EPYCD8-BMC-updates.patch \
    file://0002-Stage-complete-partition-sets.patch \
"
SRC_URI:append:epycd8-2t = "${@d.getVar('EPYCD8_UPDATE_PATCHES') if d.getVar('EPYCD8_NETWORK') == '1' else ''}"

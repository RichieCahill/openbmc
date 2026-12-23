FILESEXTRAPATHS:prepend:epycd8-2t := "${THISDIR}/${BPN}:"
PACKAGECONFIG:append:epycd8-2t = "${@' verify_signature' if d.getVar('EPYCD8_NETWORK') == '1' else ''}"
EPYCD8_UPDATE_PATCHES = " \
    file://0001-Require-authenticated-EPYCD8-BMC-updates.patch \
    file://0002-Stage-complete-partition-sets.patch \
    file://0003-Require-the-signed-EPYCD8-profile.patch \
"
SRC_URI:append:epycd8-2t = "${@d.getVar('EPYCD8_UPDATE_PATCHES') if d.getVar('EPYCD8_NETWORK') == '1' else ''}"

EPYCD8_HARDWARE_UPDATE_PATCHES = " \
    file://0004-Require-newer-EPYCD8-hardware-releases.patch \
    file://0005-Guard-EPYCD8-update-publication.patch \
    file://epycd8-update \
    file://epycd8-release.hpp \
"
SRC_URI:append:epycd8-2t = "${@d.getVar('EPYCD8_HARDWARE_UPDATE_PATCHES') if d.getVar('EPYCD8_HARDWARE') == '1' else ''}"

# Bind the check to the running build, independently of the upload.
do_configure:prepend:epycd8-2t() {
    if [ "${EPYCD8_HARDWARE}" = 1 ]; then
        install -m 0644 "${UNPACKDIR}/epycd8-release.hpp" "${S}/bmc/epycd8-release.hpp"
    fi
    if [ "${EPYCD8_NETWORK}" = 1 ]; then
        sed -i 's/@EPYCD8_PROFILE@/${EPYCD8_UPDATE_PROFILE}/g' "${S}/bmc/activation.cpp"
        grep -Fq 'profiles.front() != "${EPYCD8_UPDATE_PROFILE}"' "${S}/bmc/activation.cpp" || \
            bbfatal "Missing EPYCD8 update profile check"
    fi
}

do_install:append:epycd8-2t() {
    if [ "${EPYCD8_HARDWARE}" = 1 ]; then
        install -D -m 0755 "${UNPACKDIR}/epycd8-update" "${D}${bindir}/epycd8-update"
        ln -s ../bin/epycd8-update "${D}${libexecdir}/epycd8-stage"
    fi
}
FILES:${PN}-updater:append:epycd8-2t = " ${bindir}/epycd8-update ${libexecdir}/epycd8-stage"
RDEPENDS:${PN}-updater:append:epycd8-2t = "${@' util-linux-flock' if d.getVar('EPYCD8_HARDWARE') == '1' else ''}"

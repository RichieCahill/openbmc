FILESEXTRAPATHS:prepend:epycd8-2t := "${THISDIR}/${BPN}:"
EPYCD8_LANPLUS_POLICY = " \
    file://0001-Bound-LANplus-login-attempts-per-account.patch \
    file://epycd8-login.hpp \
"
SRC_URI:append:epycd8-2t = "${@d.getVar('EPYCD8_LANPLUS_POLICY') if d.getVar('EPYCD8_HARDWARE') == '1' else ''}"

do_configure:prepend:epycd8-2t() {
    if [ "${EPYCD8_HARDWARE}" = 1 ]; then
        install -m 0644 "${UNPACKDIR}/epycd8-login.hpp" "${S}/epycd8-login.hpp"
    fi
}

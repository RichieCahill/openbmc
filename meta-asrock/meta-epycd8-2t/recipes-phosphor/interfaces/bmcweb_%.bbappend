# Keep the KVM endpoint in the size budget, without virtual media or NBD.
PACKAGECONFIG:remove:epycd8-2t = "vm-websocket"

FILESEXTRAPATHS:prepend:epycd8-2t := "${THISDIR}/${BPN}:"
SRC_URI:append:epycd8-2t = "${@' file://0001-EPYCD8-manager-safety-actions.patch file://epycd8_safety.hpp' if d.getVar('EPYCD8_HARDWARE') == '1' else ''}"

do_configure:prepend:epycd8-2t() {
    if [ "${EPYCD8_HARDWARE}" = 1 ]; then
        install -m 0644 "${UNPACKDIR}/epycd8_safety.hpp" "${S}/redfish-core/lib/epycd8_safety.hpp"
    fi
}

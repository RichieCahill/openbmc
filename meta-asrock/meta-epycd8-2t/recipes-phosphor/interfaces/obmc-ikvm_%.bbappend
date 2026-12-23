FILESEXTRAPATHS:prepend := "${THISDIR}/${BPN}:"
SRC_URI:append:epycd8-2t = "${@' file://10-epycd8-configfs.conf' if d.getVar('EPYCD8_FULL') == '1' else ''}"
PACKAGE_ARCH:epycd8-2t = "${MACHINE_ARCH}"

do_install:append:epycd8-2t() {
    if [ "${EPYCD8_FULL}" = 1 ]; then
        install -D -m 0644 "${UNPACKDIR}/10-epycd8-configfs.conf" \
            "${D}${systemd_system_unitdir}/obmc-ikvm.service.d/10-epycd8-configfs.conf"
    fi
}

FILES:${PN}:append:epycd8-2t = " ${systemd_system_unitdir}/obmc-ikvm.service.d"
